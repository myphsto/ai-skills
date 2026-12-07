#!/usr/bin/env python3
"""Sweep speculative-decoding MTP settings for one model, with context.

MTP (multi-token prediction) self-speculation is not a free speedup: the draft
head adds a KV cache whose size scales with the context window, so enabling MTP
lowers the context ceiling you can afford on a fixed card. Tuning n-max without
re-checking context is how you end up with a config that loads but fails on the
first long request.

This script sweeps `llm.load.speculativeDecoding.draftMaxTokens` (n-max) for a
model that has an MTP head, reloading between settings and recording:

  - whether the load succeeded and at what n_ctx_slot
  - VRAM used / free
  - the largest context that still loads above the VRAM floor

It reads MTP capability from LM Studio's GGUF metadata cache, so it will not
pretend a headless model supports speculation.

Examples:
  mtp-sweep.py --model qwen/qwen4-35b-a3b
  mtp-sweep.py --model qwen/qwen4-35b-a3b --n-max 1 2 3 --floor-mib 2048
  mtp-sweep.py --model qwen/qwen4-35b-a3b --check-only
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lmspaths  # noqa: E402

MTP_DRAFT = "llm.load.speculativeDecoding.draftMtp"
MTP_MAX = "llm.load.speculativeDecoding.draftMaxTokens"
CTX_KEY = "llm.load.contextLength"


def mtp_capability(model: str, lm_home: str | None = None) -> dict:
    """Look up supportsMtp / nextnPredictLayers for a model's GGUF.

    The metadata cache is keyed by absolute GGUF path, not model key, so match
    on the model key appearing anywhere in the cached path.
    """
    home = lmspaths.resolve_home(lm_home)
    if not home:
        return {"found": False, "reason": "no LM Studio home resolved"}
    meta = home / ".internal" / "gguf-metadata-cache.json"
    if not meta.is_file():
        return {"found": False, "reason": f"no metadata cache at {meta}"}
    try:
        d = json.loads(meta.read_text())
    except json.JSONDecodeError as e:
        return {"found": False, "reason": f"metadata cache unreadable: {e}"}

    # Model key is "publisher/name"; match on the name portion only, since the
    # cached GGUF path carries the repo/dir name, not the LMS key.
    name_part = model.split("/")[-1].lower()
    hits = []
    for name, obj in d.get("json", {}).get("map", []):
        low = name.lower()
        if name_part and name_part in low:
            md = obj.get("metadata", {})
            hits.append({
                "path": name,
                "supportsMtp": md.get("supportsMtp"),
                "nextnPredictLayers": md.get("nextnPredictLayers"),
            })
    if not hits:
        return {"found": False, "reason": f"no GGUF metadata for {model}"}
    # A model can have several quants cached; report the best head available.
    best = max(hits, key=lambda h: (h["nextnPredictLayers"] or 0))
    return {"found": True, "files": hits, "best": best}


def set_field(fields: list[dict], key: str, value) -> None:
    for fld in fields:
        if isinstance(fld, dict) and fld.get("key") == key:
            fld["value"] = value
            return
    fields.append({"key": key, "value": value})


def write_config(path: Path, ctx: int | None, mtp: bool, n_max: int | None) -> None:
    d = json.loads(path.read_text())
    fields = d.setdefault("load", {}).setdefault("fields", [])
    if ctx is not None:
        set_field(fields, CTX_KEY, ctx)
    set_field(fields, MTP_DRAFT, mtp)
    if n_max is None:
        fields[:] = [f for f in fields
                     if not (isinstance(f, dict) and f.get("key") == MTP_MAX)]
    else:
        set_field(fields, MTP_MAX, n_max)
    path.write_text(json.dumps(d, indent=2) + "\n")


def vram() -> tuple[int, int]:
    """Deprecated shim — use lmspaths.gpu_mem(). Kept so old imports work."""
    return lmspaths.gpu_mem()


def n_ctx_from_log(log: Path | None) -> int | None:
    if not log or not log.is_file():
        return None
    try:
        with log.open("rb") as f:
            f.seek(max(0, log.stat().st_size - 1_000_000))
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


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True)
    ap.add_argument("--lm-home", default=None)
    ap.add_argument("--lms", default=None)
    ap.add_argument("--n-max", type=int, nargs="*", default=[1, 2, 3],
                    help="draftMaxTokens values to try (default 1 2 3)")
    ap.add_argument("--floor-mib", type=int, default=1536,
                    help="free-VRAM floor for the context sweep (default 1536)")
    ap.add_argument("--max-steps", type=int, default=16,
                    help="hard cap on total load attempts (default 16; 0 = unlimited)")
    ap.add_argument("--ctx-start", type=int, default=131072)
    ap.add_argument("--ctx-step", type=int, default=65536)
    ap.add_argument("--ctx-max", type=int, default=393216)
    ap.add_argument("--gpu", default="max")
    ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--ttl", type=int, default=60,
                    help="idle-unload TTL in seconds for each sweep load "
                         "(default 60; short so the GPU is freed promptly)")
    ap.add_argument("--load-timeout", type=int, default=300,
                    help="kill any single model load that takes longer than "
                         "this many seconds (default 300)")
    ap.add_argument("--settle", type=float, default=2.0)
    ap.add_argument("--check-only", action="store_true",
                    help="report MTP capability and exit; change nothing")
    ap.add_argument("--keep", action="store_true",
                    help="leave the config at the last swept setting instead of "
                         "restoring the original on exit")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cap = mtp_capability(a.model, a.lm_home)
    if not cap["found"]:
        print(f"no MTP capability found for {a.model}: {cap['reason']}",
              file=sys.stderr)
        return 2
    best = cap["best"]
    print(f"MTP capability for {a.model}:")
    for h in cap["files"]:
        print(f"  {Path(h['path']).name}: supportsMtp={h['supportsMtp']} "
              f"nextn={h['nextnPredictLayers']}")
    if not best["supportsMtp"]:
        print("\nno bundled MTP head — speculative decoding is unavailable; "
              "nothing to sweep.", file=sys.stderr)
        return 0
    if a.check_only:
        return 0

    root = lmspaths.config_root(a.lm_home)
    path = root / f"{a.model}.json"
    if not path.is_file():
        print(f"error: no config at {path}", file=sys.stderr)
        return 2

    # Snapshot the original so the sweep can always put it back. Without this a
    # sweep leaves the config at whatever the last iteration wrote, which is
    # surprising and can silently downgrade a tuned model.
    original = path.read_text()

    lms = a.lms or lmspaths.lms_binary(a.lm_home)
    if not lms:
        print("error: no lms CLI for this home; cannot reload between settings",
              file=sys.stderr)
        return 2

    log = None
    base = lmspaths.server_logs(a.lm_home)
    if base and base.is_dir():
        logs = sorted(base.rglob("*.log"), key=lambda p: p.stat().st_mtime)
        if logs:
            log = logs[-1]

    try:
        results, aborted = _sweep(a, path, lms, log)
    finally:
        # Always put the config back, even on error or Ctrl-C. A sweep that
        # leaves the config at its last iteration silently downgrades the model.
        lmspaths.run([lms, "unload", a.model])
        if not a.keep:
            path.write_text(original)
            print("\nconfig restored to its pre-sweep state "
                  "(use --keep to retain the last swept setting)",
                  file=sys.stderr)

    if a.json:
        print(json.dumps(results, indent=2))
    else:
        print("\nlargest context per n-max (>= {} MiB free):".format(a.floor_mib))
        for r in results:
            print(f"  n-max {r['n_max']}: {r['ceiling'] or 'none'}")
    return 1 if aborted else 0


def _sweep(a, path: Path, lms: str, log: Path | None) -> tuple[list[dict], bool]:
    """Returns (results, aborted). Aborts on low free memory or --max-steps."""
    print(f"\n{'n-max':>6} {'ctx':>9} {'loaded':>7} {'n_ctx':>9} "
          f"{'used':>8} {'free':>8}")
    results = []
    attempts = 0
    aborted = False
    for n in sorted(a.n_max):
        write_config(path, None, True, n)
        # Find the largest context that loads above the floor for this n-max.
        ceiling = None
        ctx = a.ctx_start
        while ctx <= a.ctx_max:
            attempts += 1
            if a.max_steps and attempts > a.max_steps:
                print(f"\n  ABORT: reached --max-steps {a.max_steps}",
                      file=sys.stderr)
                aborted = True
                break
            write_config(path, ctx, True, n)
            lmspaths.run([lms, "unload", a.model])
            time.sleep(a.settle)
            # Pre-flight: don't start a load that begins below the floor.
            pre_free = lmspaths.gpu_mem()[1]
            if pre_free >= 0 and pre_free < a.floor_mib:
                print(f"\n  ABORT at ctx {ctx}: {pre_free} MiB free is already "
                      f"below the {a.floor_mib} MiB floor.", file=sys.stderr)
                aborted = True
                break
            low = lmspaths.load_with_mem_guard(
                lms, a.model,
                ["--gpu", a.gpu, "--parallel", str(a.parallel),
                 "--ttl", str(a.ttl), "-y"],
                a.floor_mib, timeout_s=(a.load_timeout or None))
            if low:
                lmspaths.run([lms, "unload", a.model])
                print(f"\n  ABORT at ctx {ctx}: free GPU memory dropped below "
                      f"the {a.floor_mib} MiB floor mid-load; load process "
                      f"killed and model unloaded.", file=sys.stderr)
                aborted = True
                break
            # match the identifier field, not a substring: a longer key
            # containing this one would otherwise read as "loaded"
            loaded = any(ln.split() and ln.split()[0].split(":")[0] == a.model
                        for ln in lmspaths.run([lms, "ps"]).stdout.splitlines())
            used, free = lmspaths.gpu_mem()
            nctx = n_ctx_from_log(log) if loaded else None
            if not a.json:
                print(f"{n:>6} {ctx:>9} {str(loaded):>7} "
                      f"{str(nctx) if nctx else '-':>9} "
                      f"{used if used >= 0 else '-':>8} "
                      f"{free if free >= 0 else '-':>8}")
            if not loaded:
                break
            ceiling = ctx
            if free >= 0 and free < a.floor_mib:
                break
            ctx += a.ctx_step
        results.append({"n_max": n, "ceiling": ceiling})
        if ceiling is None and not aborted:
            print(f"  n-max {n}: no context loaded above the floor",
                  file=sys.stderr)
        if aborted:
            break
    return results, aborted


if __name__ == "__main__":
    sys.exit(main())
