#!/usr/bin/env python3
"""Conservative context sweep: find the largest context that fits, safely.

Rewrites `llm.load.contextLength` in LM Studio's per-model config, reloads the
model, and records VRAM. Stops climbing the moment free VRAM drops below a floor,
so an oversized step cannot wedge the machine — LM Studio will happily try to
allocate past the card and take the desktop with it.

The sweep is deliberately one context at a time, in ascending order. Marginal KV
cost per token is roughly linear once weights are resident, so a single failed
step is recoverable by unloading.

Examples:
  sweep-context.py --model qwen/qwen4-35b-a3b --from 131072 --to 262144
  sweep-context.py --model google/gemma-4-31b --steps 65536 98304 131072
  sweep-context.py --model foo --steps 131072 --floor-mib 2048 --dry-run
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lmspaths  # noqa: E402

DEFAULT_FLOOR_MIB = 1536


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    # Delegate to the shared runner so every lms call is time-bounded.
    return lmspaths.run(cmd, **kw)


def config_path(root: Path, model: str) -> Path:
    return root / f"{model}.json"


def set_context(path: Path, n: int) -> None:
    d = json.loads(path.read_text())
    fields = d.setdefault("load", {}).setdefault("fields", [])
    for fld in fields:
        if fld.get("key") == "llm.load.contextLength":
            fld["value"] = n
            break
    else:
        fields.append({"key": "llm.load.contextLength", "value": n})
    path.write_text(json.dumps(d, indent=2) + "\n")


def server_log_path(lm_home: str | None = None) -> Path | None:
    """Newest LM Studio server log, for reading back n_ctx_slot."""
    base = lmspaths.server_logs(lm_home)
    if base and base.is_dir():
        logs = sorted(base.rglob("*.log"), key=lambda p: p.stat().st_mtime)
        if logs:
            return logs[-1]
    return None


def tail_n_ctx(log: Path | None, before: int) -> int | None:
    """n_ctx_slot from the newest load_model line in the tail of the log."""
    if not log or not log.is_file():
        return None
    try:
        with log.open("rb") as f:
            f.seek(max(0, log.stat().st_size - 2_000_000))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    hits = [ln for ln in tail.splitlines() if "n_ctx_slot =" in ln]
    if not hits:
        return None
    try:
        return int(hits[-1].split("n_ctx_slot = ")[1].split(",")[0])
    except (IndexError, ValueError):
        return None


def ps_loaded(cli: str, model: str) -> bool | None:
    """Is the model listed by `lms ps`? None when the CLI itself crashes.

    The Bun-based CLI occasionally segfaults on `ps`; treating that as "not
    loaded" would abort a sweep whose load actually succeeded.
    """
    for _ in range(3):
        r = run([cli, "ps"])
        out = r.stdout or ""
        if r.returncode == 0 and "Bun has crashed" not in out:
            # match the identifier field, not a substring: a longer key
            # containing this one would otherwise read as "loaded"
            return any(ln.split() and ln.split()[0].split(":")[0] == model
                       for ln in out.splitlines())
        time.sleep(0.5)
    return None


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--model", required=True, help="model key, e.g. qwen/qwen4-35b-a3b")
    ap.add_argument("--config-root", type=Path, default=None)
    ap.add_argument("--lm-home", default=None,
                    help="LM Studio home dir (or set $LM_STUDIO_HOME)")
    ap.add_argument("--lms", default=None, help="path to lms CLI")
    ap.add_argument("--from", dest="lo", type=int, default=0,
                    help="first context to try (0 = use --steps)")
    ap.add_argument("--to", dest="hi", type=int, default=0,
                    help="last context to try (0 = use --steps)")
    ap.add_argument("--steps", type=int, nargs="*", default=None,
                    help="explicit ascending context list (overrides --from/--to)")
    ap.add_argument("--floor-mib", type=int, default=DEFAULT_FLOOR_MIB,
                    help="stop when free VRAM drops below this (default 1536)")
    ap.add_argument("--max-steps", type=int, default=16,
                    help="hard cap on load attempts (default 16; 0 = unlimited)")
    ap.add_argument("--gpu", default="max")
    ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--ttl", type=int, default=60,
                    help="idle-unload TTL in seconds for each sweep load "
                         "(default 60; the model auto-ejects shortly after "
                         "the sweep ends)")
    ap.add_argument("--load-timeout", type=int, default=300,
                    help="kill any single model load that takes longer than "
                         "this many seconds (default 300)")
    ap.add_argument("--settle", type=float, default=2.0,
                    help="seconds to wait after unload before reload")
    ap.add_argument("--keep", action="store_true",
                    help="leave the config at the last swept value instead of "
                         "restoring the original on exit")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    root = a.config_root or lmspaths.config_root(a.lm_home)
    path = config_path(root, a.model)
    if not path.is_file():
        print(f"error: no config at {path}\n"
              f"       run lms-doctor.py, or pass --config-root / --lm-home",
              file=sys.stderr)
        return 2

    # Snapshot the original so the sweep can always put it back. Without this a
    # sweep leaves the config at whatever the last iteration wrote — surprising,
    # and it can silently downgrade a tuned model (this happened in practice).
    original = path.read_text()

    if a.steps:
        ctxs = sorted(a.steps)
    else:
        if a.hi <= 0:
            print("error: need --to or --steps", file=sys.stderr)
            return 2
        step = 32768
        ctxs = list(range(a.lo or step, a.hi + 1, step))

    lms = a.lms or lmspaths.lms_binary(a.lm_home)
    if not lms and not a.dry_run:
        print("warn: lms CLI not found; will edit config but cannot reload",
              file=sys.stderr)

    if a.dry_run:
        print(f"would try: {ctxs}")
        print(f"config:    {path}")
        print(f"floor:     {a.floor_mib} MiB free")
        return 0

    if not lms:
        print("warn: no `lms` CLI for this home — VRAM readings below are from "
              "whatever GPU tooling is on PATH and may describe a different "
              "install; the context values are still written correctly",
              file=sys.stderr)

    print(f"{'ctx':>9} {'loaded':>7} {'n_ctx':>9} {'used MiB':>9} {'free MiB':>9}")
    log = server_log_path(a.lm_home)
    best = None
    rc = 0
    attempts = 0
    if lms and lmspaths.gpu_mem()[1] < 0:
        print("warn: no GPU telemetry (nvidia-smi) — the free-memory floor "
              "cannot be enforced; the sweep will climb the whole range up to "
              f"--max-steps {a.max_steps or '(unlimited)'}", file=sys.stderr)
    try:
        for n in ctxs:
            attempts += 1
            if a.max_steps and attempts > a.max_steps:
                print(f"\n  ABORT: reached --max-steps {a.max_steps}",
                      file=sys.stderr)
                rc = 1
                break
            if lms:
                run([lms, "unload", a.model])
                time.sleep(a.settle)
                # Pre-flight: refuse to start a load that would push the
                # machine below the floor. Aborting before the load beats
                # aborting after the GPU has already thrashed.
                pre_used, pre_free = lmspaths.gpu_mem()
                if pre_free >= 0 and pre_free < a.floor_mib:
                    print(f"\n  ABORT at {n}: {pre_free} MiB free is already "
                          f"below the {a.floor_mib} MiB floor. Free memory "
                          f"(unload other models) before sweeping.",
                          file=sys.stderr)
                    rc = 1
                    break
            set_context(path, n)

            loaded = False
            if lms:
                low = lmspaths.load_with_mem_guard(
                    lms, a.model,
                    ["--gpu", a.gpu, "--parallel", str(a.parallel),
                     "--ttl", str(a.ttl), "-y"],
                    a.floor_mib, timeout_s=(a.load_timeout or None))
                if low:
                    run([lms, "unload", a.model])
                    print(f"\n  ABORT at {n}: free GPU memory dropped below "
                          f"the {a.floor_mib} MiB floor mid-load; load process "
                          f"killed and model unloaded.", file=sys.stderr)
                    rc = 1
                    break
                loaded = ps_loaded(lms, a.model)
                if loaded is None:
                    # `lms ps` crashed: infer from GPU memory rather than
                    # failing a load that actually succeeded.
                    used_now, _ = lmspaths.gpu_mem()
                    loaded = (pre_used >= 0 and used_now >= 0
                              and used_now >= pre_used + 512)

            used, free = lmspaths.gpu_mem()
            nctx = tail_n_ctx(log, 0) if lms else None
            print(f"{n:>9} {str(loaded) if lms else '-':>7} "
                  f"{str(nctx) if nctx else '-':>9} "
                  f"{used if used >= 0 else '-':>9} {free if free >= 0 else '-':>9}")

            if lms and not loaded:
                print(f"\n  load failed at {n}: model not listed by `lms ps` "
                      f"and GPU memory did not rise; check the server log.",
                      file=sys.stderr)
                rc = 1
                break

            best = n
            if free >= 0 and free < a.floor_mib:
                print(f"\n  STOP: {free} MiB free < {a.floor_mib} MiB floor. "
                      f"Largest passing step: {best}", file=sys.stderr)
                sys.stderr.flush()
                break
    finally:
        # Always restore: config back to its original value, nothing left
        # resident holding VRAM. A sweep that stops midway must not wedge the
        # desktop or silently downgrade the model.
        if lms:
            run([lms, "unload", a.model])
        if not a.keep:
            path.write_text(original)
            print("\nconfig restored to its pre-sweep state "
                  "(use --keep to retain the last swept value)", file=sys.stderr)

    sys.stdout.flush()
    if best and lms:
        print(f"\nlargest context that loaded with >= {a.floor_mib} MiB free: {best}")
    elif best:
        print(f"\nconfigs written up to {best}; reload LM Studio to apply. "
              f"No CLI was available to verify a load.", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
