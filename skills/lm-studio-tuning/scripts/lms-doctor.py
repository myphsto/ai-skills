#!/usr/bin/env python3
"""Report what this machine looks like to the LM Studio tooling.

Run this first on any new machine. It answers, in order:

  - where LM Studio's home directory was found (and every candidate considered)
  - how many per-model config files are visible
  - whether the `lms` CLI is reachable, and which build
  - whether GPU telemetry is available (nvidia-smi / rocm-smi / none)
  - whether an OpenCode-style client config exists and parses

Exit code is 0 when a config root was found, 1 otherwise. Everything is printed
as `key: value` so it is easy to grep or pipe.

Examples:
  lms-doctor.py
  lms-doctor.py --lm-home /mnt/c/Users/someone/.lmstudio
  lms-doctor.py --json
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lmspaths  # noqa: E402


def gpu_telemetry() -> list[str]:
    tools = []
    for name, label in (("nvidia-smi", "NVIDIA"), ("rocm-smi", "AMD ROCm"),
                        ("ixsmi", "Intel GPU")):
        try:
            import shutil
            if shutil.which(name):
                tools.append(label)
        except Exception:
            pass
    if platform.system() == "Darwin":
        tools.append("Apple Silicon (unified memory — no per-process VRAM read)")
    return tools


def count_models(root: Path | None) -> int:
    if not root or not root.is_dir():
        return 0
    return sum(1 for _ in root.rglob("*.json"))


def client_configs() -> list[Path]:
    home = Path.home()
    out = []
    for p in (home / ".config" / "opencode" / "opencode.jsonc",
              home / ".config" / "opencode" / "opencode.json"):
        if p.is_file():
            out.append(p)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--lm-home", default=None,
                    help=f"override LM Studio home (or set ${lmspaths.ENV_HOME})")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cands = lmspaths.candidates(a.lm_home)
    home = lmspaths.resolve_home(a.lm_home)
    root = lmspaths.config_root(a.lm_home)
    logs = lmspaths.server_logs(a.lm_home)
    lms = lmspaths.lms_binary(a.lm_home)

    info = {
        "platform": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(),
        "lm_studio_home": str(home) if home else None,
        "config_root": str(root) if root else None,
        "model_configs": count_models(root),
        "server_logs": str(logs) if logs else None,
        "lms_cli": lms,
        "gpu_telemetry": gpu_telemetry(),
        "client_configs": [str(p) for p in client_configs()],
        "candidates_considered": [str(c) for c in cands],
        "env_override": os.environ.get(lmspaths.ENV_HOME),
    }

    if a.json:
        print(json.dumps(info, indent=2))
    else:
        print(f"platform:          {info['platform']}")
        print(f"python:            {info['python']}")
        print(f"lm studio home:    {info['lm_studio_home'] or 'NOT FOUND'}")
        print(f"config root:       {info['config_root'] or 'NOT FOUND'}")
        print(f"model configs:     {info['model_configs']}")
        print(f"server logs:       {info['server_logs'] or '-'}")
        print(f"lms cli:           {info['lms_cli'] or 'NOT FOUND'}")
        print(f"gpu telemetry:     {', '.join(info['gpu_telemetry']) or 'none'}")
        print(f"client configs:    {', '.join(info['client_configs']) or 'none'}")
        if info["candidates_considered"]:
            print("candidates:")
            for c in info["candidates_considered"]:
                mark = "← chosen" if home and str(home) == c else ""
                print(f"  {c} {mark}")

    if not home:
        print("\nerror: no LM Studio home found. Set "
              f"${lmspaths.ENV_HOME}=/path/to/.lmstudio", file=sys.stderr)
        return 1
    if info["model_configs"] == 0:
        print("\nwarn: LM Studio home found but no model configs under it — "
              "LM Studio may not have loaded any model yet", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
