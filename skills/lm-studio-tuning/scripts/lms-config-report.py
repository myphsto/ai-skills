#!/usr/bin/env python3
"""Read LM Studio's per-model load configs and report what is implicit.

LM Studio writes one JSON file per model under
`.lmstudio/.internal/user-concrete-model-default-config/<publisher>/<model>.json`.
These are the *effective* defaults for every load, including JIT loads that no
one asked for. Fields left absent fall back to LM Studio's internal guess, which
is exactly the kind of value that changes under you after an update.

This script makes that invisible fallback visible:

  - models with no contextLength at all (pure inheritance)
  - models pinned below their own native max_context_length
  - KV cache quantization state (checked vs. unchecked, and the type)
  - offloadRatio presence (absent => LM Studio estimates, not "all layers")

Output is JSON on stdout so it composes with jq; diagnostics go to stderr.

Examples:
  lms-config-report.py --list
  lms-config-report.py --json
  lms-config-report.py --model MODEL
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lmspaths  # noqa: E402

# Field keys seen in the wild. Anything else is passed through but flagged.
KEY_CONTEXT = "llm.load.contextLength"
KEY_KV = "llm.load.llama.kCacheQuantizationType"
KEY_VKV = "llm.load.llama.vCacheQuantizationType"
KEY_OFFLOAD = "llm.load.llama.acceleration.offloadRatio"
KEY_KV_OFFLOAD = "llm.load.offloadKVCacheToGpu"
KEY_EXPERT_RATIO = "llm.load.numCpuExpertLayersRatio"
KEY_PARALLEL = "llm.load.numParallelSessions"
KEY_FLASH = "llm.load.llama.flashAttention"
KEY_MMAP = "llm.load.llama.tryMmap"
KEY_BATCH = "llm.load.llama.evalBatchSize"
KEY_TEMPLATE = "llm.load.promptTemplate"
KEY_MTP_DRAFT = "llm.load.speculativeDecoding.draftMtp"
KEY_MTP_MAX = "llm.load.speculativeDecoding.draftMaxTokens"


def find_models(root: Path) -> dict[str, dict]:
    """key -> parsed config, keyed by publisher/model as LM Studio addresses them."""
    out: dict[str, dict] = {}
    if not root.is_dir():
        return out
    for dirpath, _, files in os.walk(root):
        for f in files:
            if not f.endswith(".json"):
                continue
            p = Path(dirpath) / f
            key = p.relative_to(root).with_suffix("").as_posix()
            try:
                out[key] = json.loads(p.read_text())
            except json.JSONDecodeError as e:
                print(f"warn: {key}: invalid JSON ({e})", file=sys.stderr)
    return out


def fields_of(cfg: dict) -> dict:
    return {
        fld.get("key"): fld.get("value")
        for fld in cfg.get("load", {}).get("fields", [])
        if isinstance(fld, dict)
    }


def unwrap(value):
    """LMS wraps some values as {checked: bool, value: x}."""
    if isinstance(value, dict) and "value" in value and "checked" in value:
        return {"checked": value["checked"], "value": value["value"]}
    return value


def summarize(key: str, cfg: dict, native_max: int | None) -> dict:
    f = fields_of(cfg)
    ctx = f.get(KEY_CONTEXT)
    offload = f.get(KEY_OFFLOAD)
    kv = unwrap(f.get(KEY_KV))
    vkv = unwrap(f.get(KEY_VKV))

    notes = []
    if native_max is None:
        notes.append("no API entry for this key (not loaded / not served) — "
                     "native max unknown")
    if ctx is None:
        notes.append("contextLength ABSENT -> inherits LM Studio internal default")
    elif native_max and isinstance(ctx, int) and ctx < native_max:
        notes.append(f"contextLength {ctx} is below native max {native_max}")
    if offload is None:
        notes.append("offloadRatio ABSENT -> LM Studio estimates layer offload")
    elif offload == 1:
        notes.append("offloadRatio=1 (all layers on GPU; KV/expert placement separate)")
    if f.get(KEY_KV_OFFLOAD) is False:
        notes.append("KV cache in system RAM (--no-kv-offload): slow at long context")
    ratio = f.get(KEY_EXPERT_RATIO)
    if isinstance(ratio, (int, float)) and ratio > 0:
        notes.append(f"MoE expert layers on CPU ratio={ratio:g} (--n-cpu-moe)")
    if f.get(KEY_PARALLEL) is not None:
        notes.append(f"parallel sessions pinned to {f.get(KEY_PARALLEL)}")
    if kv is None:
        notes.append("no KV quantization set")
    elif isinstance(kv, dict):
        if not kv.get("checked"):
            notes.append(f"KV quant present but UNCHECKED ({kv.get('value')})")
        else:
            notes.append(f"KV quant {kv.get('value')} (configured in file; "
                         f"not verified against a load)")
    if f.get(KEY_TEMPLATE):
        notes.append("custom prompt template pinned")
    if f.get(KEY_MTP_DRAFT):
        notes.append(f"MTP on, draftMaxTokens={f.get(KEY_MTP_MAX)}")
    mmap = f.get(KEY_MMAP)
    if mmap is None:
        notes.append("tryMmap ABSENT -> LM Studio default; first-request "
                     "prefill can stall on page faults")
    elif mmap is not False:
        notes.append("tryMmap=true -> weights stay mmap'd; expect slow first "
                     "prefill and low tok/s until pages are resident")

    return {
        "key": key,
        "contextLength": ctx,
        "nativeMax": native_max,
        "offloadRatio": offload,
        "flashAttention": f.get(KEY_FLASH),
        "mmap": f.get(KEY_MMAP),
        "evalBatchSize": f.get(KEY_BATCH),
        "kvQuant": kv,
        "vCacheQuant": vkv,
        "fieldCount": len(f),
        "notes": notes,
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--config-root", type=Path, default=None,
                    help="user-concrete-model-default-config directory")
    ap.add_argument("--lm-home", default=None,
                    help="LM Studio home dir (or set $LM_STUDIO_HOME)")
    ap.add_argument("--native-max", type=Path, default=None,
                    help="JSON file mapping model key -> native max_context_length "
                         "(from `curl .../api/v1/models`)")
    ap.add_argument("--model", action="append", default=None,
                    help="restrict to these keys (repeatable)")
    ap.add_argument("--list", action="store_true", help="table of keys only")
    ap.add_argument("--json", action="store_true", help="emit JSON array")
    ap.add_argument("--notes", action="store_true",
                    help="show the implicit-value notes (default with --json)")
    a = ap.parse_args()

    root = a.config_root or lmspaths.config_root(a.lm_home)
    models = find_models(root)
    if not models:
        print(f"error: no model configs found under {root}\n"
              f"       run lms-doctor.py, or pass --config-root / --lm-home",
              file=sys.stderr)
        return 2

    native = {}
    if a.native_max and Path(a.native_max).is_file():
        for m in json.loads(Path(a.native_max).read_text()).get("models", []):
            if m.get("key"):
                native[m["key"]] = m.get("max_context_length")

    want = set(a.model) if a.model else None
    keys = sorted(k for k in models if not want or k in want)

    if a.list:
        for k in keys:
            print(k)
        return 0

    rows = [summarize(k, models[k], native.get(k)) for k in keys]
    if a.json:
        print(json.dumps(rows, indent=2))
        return 0

    print(f"{'model':38} {'ctx':>9} {'native':>9} {'offload':>8} "
          f"{'kv':>7} {'mmap':>7} {'fields':>6}")
    for r in rows:
        ctx = r["contextLength"] if r["contextLength"] is not None else "-"
        nat = r["nativeMax"] if r["nativeMax"] is not None else "?"
        off = r["offloadRatio"] if r["offloadRatio"] is not None else "absent"
        kv = "-"
        if isinstance(r["kvQuant"], dict):
            kv = f"{r['kvQuant'].get('value')}{'*' if not r['kvQuant'].get('checked') else ''}"
        mm = r["mmap"] if r["mmap"] is not None else "absent"
        print(f"{r['key']:38} {str(ctx):>9} {str(nat):>9} {str(off):>8} "
              f"{str(kv):>7} {str(mm):>7} {r['fieldCount']:>6}")
    if a.notes:
        print()
        for r in rows:
            for n in r["notes"]:
                print(f"  {r['key']}: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
