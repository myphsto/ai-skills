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
import shutil
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_FLOOR_MIB = 1536


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def vram_mib() -> tuple[int, int]:
    """(used, free) MiB. Returns (-1, -1) if nvidia-smi is unavailable."""
    r = run(["nvidia-smi", "--query-gpu=memory.used,memory.free",
             "--format=csv,noheader,nounits"])
    if r.returncode != 0:
        return -1, -1
    try:
        used, free = (int(x) for x in r.stdout.strip().split(","))
        return used, free
    except ValueError:
        return -1, -1


def default_config_root() -> Path:
    home = Path.home()
    for c in [home / ".lmstudio" / ".internal" / "user-concrete-model-default-config",
              Path("/mnt/c/Users") / Path.home().name / ".lmstudio"
              / ".internal" / "user-concrete-model-default-config"]:
        if c.is_dir():
            return c
    return home / ".lmstudio" / ".internal" / "user-concrete-model-default-config"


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


def server_log_path() -> Path | None:
    """Newest LM Studio server log, for reading back n_ctx_slot."""
    home = Path.home()
    for base in [home / ".lmstudio" / "server-logs",
                 Path("/mnt/c/Users") / home.name / ".lmstudio" / "server-logs"]:
        if base.is_dir():
            logs = sorted(base.rglob("*.log"), key=lambda p: p.stat().st_mtime)
            if logs:
                return logs[-1]
    return None


def tail_n_ctx(log: Path | None, before: int) -> int | None:
    """n_ctx_slot from the newest load_model line after offset `before`."""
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


def lms_binary() -> str | None:
    for name in ("lms", "lms.exe"):
        p = shutil.which(name)
        if p:
            return p
    home = Path.home()
    for c in [home / ".lmstudio" / "bin" / "lms",
              Path("/mnt/c/Users") / home.name / ".lmstudio" / "bin" / "lms.exe"]:
        if c.exists():
            return str(c)
    return None


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--model", required=True, help="model key, e.g. qwen/qwen4-35b-a3b")
    ap.add_argument("--config-root", type=Path, default=None)
    ap.add_argument("--lms", default=None, help="path to lms CLI")
    ap.add_argument("--from", dest="lo", type=int, default=0,
                    help="first context to try (0 = use --steps)")
    ap.add_argument("--to", dest="hi", type=int, default=0,
                    help="last context to try (0 = use --steps)")
    ap.add_argument("--steps", type=int, nargs="*", default=None,
                    help="explicit ascending context list (overrides --from/--to)")
    ap.add_argument("--floor-mib", type=int, default=DEFAULT_FLOOR_MIB,
                    help="stop when free VRAM drops below this (default 1536)")
    ap.add_argument("--gpu", default="max")
    ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--ttl", type=int, default=600)
    ap.add_argument("--settle", type=float, default=2.0,
                    help="seconds to wait after unload before reload")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    root = a.config_root or default_config_root()
    path = config_path(root, a.model)
    if not path.is_file():
        print(f"error: no config at {path}\n"
              f"       check `lms-config-report.py --list` for the real key",
              file=sys.stderr)
        return 2

    if a.steps:
        ctxs = sorted(a.steps)
    else:
        if a.hi <= 0:
            print("error: need --to or --steps", file=sys.stderr)
            return 2
        step = 32768
        ctxs = list(range(a.lo or step, a.hi + 1, step))

    lms = a.lms or lms_binary()
    if not lms and not a.dry_run:
        print("warn: lms CLI not found; will edit config but cannot reload",
              file=sys.stderr)

    if a.dry_run:
        print(f"would try: {ctxs}")
        print(f"config:    {path}")
        print(f"floor:     {a.floor_mib} MiB free")
        return 0

    print(f"{'ctx':>9} {'loaded':>7} {'n_ctx':>9} {'used MiB':>9} {'free MiB':>9}")
    log = server_log_path()
    best = None
    results = []
    for n in ctxs:
        if lms:
            run([lms, "unload", "--all"])
            time.sleep(a.settle)
        set_context(path, n)

        loaded = False
        if lms:
            r = run([lms, "load", a.model, "--gpu", a.gpu,
                     "--parallel", str(a.parallel), "--ttl", str(a.ttl), "-y"])
            loaded = a.model in run([lms, "ps"]).stdout

        used, free = vram_mib()
        nctx = tail_n_ctx(log, 0) if lms else None
        print(f"{n:>9} {str(loaded) if lms else '-':>7} "
              f"{str(nctx) if nctx else '-':>9} "
              f"{used if used >= 0 else '-':>9} {free if free >= 0 else '-':>9}")

        if lms and not loaded:
            tail = " ".join(r.stdout.split())[-160:]
            print(f"\n  load failed at {n}: {tail}", file=sys.stderr)
            print(f"  config left at {n}; set it back or pick a lower step",
                  file=sys.stderr)
            sys.stderr.flush()
            return 1

        best = n
        if free >= 0 and free < a.floor_mib:
            print(f"\n  STOP: {free} MiB free < {a.floor_mib} MiB floor. "
                  f"Largest passing step: {best}", file=sys.stderr)
            sys.stderr.flush()
            break

    sys.stdout.flush()
    if best:
        print(f"\nlargest context that loaded with >= {a.floor_mib} MiB free: {best}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
