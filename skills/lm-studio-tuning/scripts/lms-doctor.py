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
import urllib.error
import urllib.parse
import urllib.request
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


def topology() -> dict:
    """Where this shell sits relative to the LM Studio server.

    Under WSL2 the server runs on the Windows host. Classic NAT exposes it at
    the default-gateway address rather than localhost; mirrored networking
    exposes it on localhost. One probe of each candidate answers the topology
    in a line, so nobody has to go looking for the server the hard way.
    """
    distro = lmspaths.wsl_distro()
    info: dict = {"environment": f"WSL2 ({distro})" if distro else "native"}
    if not distro:
        return info
    r = lmspaths.run(["ip", "-4", "route", "show", "default"], timeout=5)
    gw = None
    if r.returncode == 0:
        parts = r.stdout.split()
        if "via" in parts:
            gw = parts[parts.index("via") + 1]
    info["windows_host_candidate"] = gw
    probes = {"localhost": "http://localhost:1234/v1/models"}
    if gw:
        probes[f"gateway ({gw})"] = f"http://{gw}:1234/v1/models"
    reachable = {}
    opener = urllib.request.build_opener()
    for label, url in probes.items():
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            reachable[label] = f"unsupported URL scheme ({parsed.scheme or 'none'})"
            continue
        try:
            with opener.open(parsed.geturl(), timeout=2) as resp:
                reachable[label] = f"up (HTTP {resp.status})"
        except urllib.error.HTTPError as e:
            # 401 still means the server is there and wants a key.
            reachable[label] = f"up (HTTP {e.code} — needs API key)" if e.code == 401 else f"HTTP {e.code}"
        except Exception:
            reachable[label] = "unreachable"
    info["server_probes"] = reachable
    return info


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
        "topology": topology(),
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
        topo = info["topology"]
        print(f"environment:       {topo['environment']}")
        if "windows_host_candidate" in topo:
            print(f"windows host:      {topo['windows_host_candidate'] or 'unknown'} (WSL2 NAT gateway)")
            for label, status in topo["server_probes"].items():
                print(f"  server @ {label}: {status}")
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
