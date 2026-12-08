#!/usr/bin/env python3
"""Shared LM Studio path discovery.

LM Studio keeps its state in one directory per user. The location is the same on
every platform — `~/.lmstudio` — but *which* `~` matters:

  - native Linux / macOS: `$HOME/.lmstudio`
  - WSL2 with LM Studio on the Windows host: the install lives on the Windows
    side, reachable at `/mnt/c/Users/<windows-user>/.lmstudio`. The WSL
    username and the Windows username are frequently different, so deriving the
    Windows path from the POSIX one is wrong more often than right.

Discovery therefore prefers evidence over inference:

  1. `LM_STUDIO_HOME` / `--lm-home` if set
  2. the POSIX `$HOME/.lmstudio`, if it exists
  3. Windows-side homes under `/mnt/c/Users/*/.lmstudio`, found by
     enumeration (only when such a mount exists)

Nothing here is WSL-specific; the `/mnt/c` branch only fires when such a mount
exists, so native Linux and macOS take the plain `$HOME` path.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

ENV_HOME = "LM_STUDIO_HOME"
# Default wall-clock cap for any subprocess. Without this a hung `lms load`
# blocks the caller forever — the machine keeps loading while the script sits
# there. Bounded is always better than unbounded, even if the bound is generous.
DEFAULT_TIMEOUT = 180
# Wall-clock cap for a single model load inside the memory guard. When it
# trips, the waiting CLI process is killed — but that does NOT cancel the
# server-side load; it runs to completion, and the caller's targeted
# `lms unload` is what actually frees the VRAM.
DEFAULT_LOAD_TIMEOUT = 300
INTERNAL = ".internal"
CONFIG_SUBDIR = Path(INTERNAL) / "user-concrete-model-default-config"
SERVER_LOGS_SUBDIR = Path("server-logs")
BIN_SUBDIR = Path("bin")


def wsl_distro() -> str | None:
    """Name of the WSL distro this process runs in, None on native Linux.

    Two signals, cheapest first: `$WSL_DISTRO_NAME` (set by WSL in every
    shell) and a `microsoft` token in `/proc/version` (the kernel build
    string). Deliberately minimal — no kernel-version matrices.
    """
    name = os.environ.get("WSL_DISTRO_NAME")
    if name:
        return name
    try:
        if "microsoft" in Path("/proc/version").read_text(errors="replace").lower():
            return "WSL"
    except OSError:
        pass
    return None


def _wsl_windows_homes() -> list[Path]:
    """Candidate `~/.lmstudio` dirs on the Windows side of a WSL mount.

    Only considered when /mnt/c exists. Enumerates real Windows profile dirs
    rather than assuming the WSL username maps onto one.
    """
    root = Path("/mnt/c/Users")
    if not root.is_dir():
        return []
    out = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []
    for p in entries:
        if p.is_dir() and not p.name.startswith("$"):
            cand = p / ".lmstudio"
            if cand.is_dir():
                out.append(cand)
    return out


def candidates(explicit: str | Path | None = None) -> list[Path]:
    """Ordered candidate `.lmstudio` home directories."""
    out: list[Path] = []
    if explicit:
        out.append(Path(explicit).expanduser())
    env = os.environ.get(ENV_HOME)
    if env:
        out.append(Path(env).expanduser())
    home = Path.home()
    if (home / ".lmstudio").is_dir():
        out.append(home / ".lmstudio")
    out.extend(_wsl_windows_homes())
    # De-duplicate while preserving order.
    seen, uniq = set(), []
    for c in out:
        r = str(c.resolve()) if c.exists() else str(c)
        if r not in seen:
            seen.add(r)
            uniq.append(c)
    return uniq


def resolve_home(explicit: str | Path | None = None) -> Path | None:
    """First candidate that looks like an LM Studio home (has .internal)."""
    for c in candidates(explicit):
        if (c / INTERNAL).is_dir():
            return c
    # Nothing has .internal; fall back to the first existing candidate so that
    # error messages can name a real path.
    for c in candidates(explicit):
        if c.exists():
            return c
    return None


def config_root(explicit: str | Path | None = None) -> Path | None:
    home = resolve_home(explicit)
    return home / CONFIG_SUBDIR if home else None


def server_logs(explicit: str | Path | None = None) -> Path | None:
    home = resolve_home(explicit)
    return home / SERVER_LOGS_SUBDIR if home else None


def lms_binary(explicit: str | None = None) -> str | None:
    """Locate the `lms` CLI belonging to the resolved LM Studio home.

    Prefers the copy inside that home, because it is the build that matches the
    configs being edited. Only falls back to PATH when the home ships no CLI —
    a PATH `lms` from a *different* install would silently edit the wrong one.
    """
    home = resolve_home(explicit)
    if home:
        bin_dir = home / BIN_SUBDIR
        for name in ("lms", "lms.exe", "lms.cmd"):
            p = bin_dir / name
            if p.is_file() and os.access(p, os.X_OK):
                return str(p)
    if home is None:
        return shutil.which("lms") or shutil.which("lms.exe")
    return None


def run(cmd: list[str], timeout: int | None = None) -> subprocess.CompletedProcess:
    # timeout=None means "use the default", not "wait forever". Callers that need
    # a longer bound pass it explicitly.
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        class _R:
            returncode = 124
            stdout = ""
            stderr = f"command timed out after {timeout}s: {' '.join(cmd)}"
        return _R()  # type: ignore[return-value]
    except OSError as e:
        class _R:
            returncode = 127
            stdout = ""
            stderr = str(e)
        return _R()  # type: ignore[return-value]


def gpu_mem() -> tuple[int, int]:
    """(used, free) MiB from nvidia-smi. (-1, -1) if unavailable."""
    r = run(["nvidia-smi", "--query-gpu=memory.used,memory.free",
             "--format=csv,noheader,nounits"], timeout=10)
    if r.returncode != 0:
        return -1, -1
    try:
        used, free = (int(x) for x in r.stdout.strip().split(","))
        return used, free
    except ValueError:
        return -1, -1


def load_with_mem_guard(cli: str, model: str, load_args: list[str],
                        floor_mib: int, mem_reader=gpu_mem,
                        poll: float = 1.0, timeout_s: int | None = None) -> bool:
    """Run `<cli> load <model> ...` watching free GPU memory while it loads.

    Returns True if the guard tripped — free memory dropped below floor_mib, or
    the load exceeded timeout_s — and the waiting CLI process was killed. The
    kill only stops the client wait: `lms load` is a thin client, so the
    server-side load still runs to completion or failure; the caller's targeted
    `lms unload` is what actually frees the VRAM. A sweep must abort the moment
    the machine gets tight or a load stalls — not climb until something crashes.

    mem_reader is injectable so the guard can be tested without a GPU.
    """
    if timeout_s is None:
        timeout_s = DEFAULT_LOAD_TIMEOUT
    cmd = [cli, "load", model, *load_args]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except OSError:
        return False
    low = False
    start = time.monotonic()
    while proc.poll() is None:
        _, free = mem_reader()
        if free >= 0 and free < floor_mib:
            low = True
            proc.kill()
            break
        if time.monotonic() - start > timeout_s:
            low = True
            proc.kill()
            break
        time.sleep(poll)
    return low
