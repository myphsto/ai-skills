#!/usr/bin/env python3
"""Keep LM Studio and an OpenCode-style client config's context limits in sync.

LM Studio's per-model config is the source of truth for how much context a model
can actually serve. A client config (OpenCode's `opencode.jsonc`, or anything
else that declares `limit.context`) that disagrees with it produces silent
truncation: the client thinks it has 262144, the server silently stops at 45000,
and the failure looks like the model forgetting things.

This script reads both, reports the mismatches, and can write the client limits
to match LM Studio. It never guesses a context — if LM Studio has no
contextLength for a model it is reported as "unset" and left alone.

Examples:
  sync-limits.py --check
  sync-limits.py --apply
  sync-limits.py --apply --add-missing
  sync-limits.py --apply --output 16384 --input-headroom 16384

--add-missing is report-only on its own; it needs --apply to write the
absent-from-client models (a .pre-sync backup is kept).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lmspaths  # noqa: E402


def lms_contexts(root: Path) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("*.json")):
        key = p.relative_to(root).with_suffix("").as_posix()
        try:
            d = json.loads(p.read_text())
        except json.JSONDecodeError:
            out[key] = None
            continue
        ctx = None
        for fld in d.get("load", {}).get("fields", []):
            if isinstance(fld, dict) and fld.get("key") == "llm.load.contextLength":
                ctx = fld.get("value")
        out[key] = ctx if isinstance(ctx, int) else None
    return out


def read_jsonc(path: Path) -> dict:
    """Load a JSONC/JSON5-ish file: strip comments and trailing commas.

    Editor-written configs commonly carry `//` comments and trailing commas,
    neither of which `json.loads` accepts. Commas are only removed when the next
    non-whitespace, non-comment character closes the container, so commas inside
    strings and legitimate separators are untouched.
    """
    text = path.read_text()
    # Pass 1: strip comments, tracking string state.
    stripped, i, n = [], 0, len(text)
    in_str = False
    while i < n:
        c = text[i]
        if in_str:
            stripped.append(c)
            if c == "\\":
                if i + 1 < n:
                    stripped.append(text[i + 1])
                    i += 2
                    continue
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            stripped.append(c)
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            stripped.append(c)
            i += 1
    # Pass 2: drop trailing commas before a closing bracket.
    s = "".join(stripped)
    out = []
    for idx, ch in enumerate(s):
        if ch == ",":
            j = idx + 1
            while j < len(s) and s[j] in " \t\r\n":
                j += 1
            if j < len(s) and s[j] in "}]" :
                continue  # trailing comma: skip it
        out.append(ch)
    return json.loads("".join(out))


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--client-config", type=Path, default=None,
                    help="OpenCode config (default ~/.config/opencode/opencode.jsonc)")
    ap.add_argument("--provider", default="localllm",
                    help="provider block holding the local models (default localllm)")
    ap.add_argument("--config-root", type=Path, default=None)
    ap.add_argument("--lm-home", default=None,
                    help="LM Studio home dir (or set $LM_STUDIO_HOME)")
    ap.add_argument("--apply", action="store_true",
                    help="write matching limits back to the client config "
                         "(rewrites it as plain JSON — comments are not "
                         "preserved; a .pre-sync backup is kept)")
    ap.add_argument("--check", action="store_true", help="report only (default)")
    ap.add_argument("--output", type=int, default=16384,
                    help="limit.output to set (default 16384)")
    ap.add_argument("--input-headroom", type=int, default=16384,
                    help="limit.input = context - this (default 16384)")
    ap.add_argument("--add-missing", action="store_true",
                    help="also add models that exist in LM Studio but have no "
                         "client entry; still needs --apply to write them "
                         "(without it they are reported only)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    client = a.client_config or Path.home() / ".config" / "opencode" / "opencode.jsonc"
    root = a.config_root or lmspaths.config_root(a.lm_home)

    lms = lms_contexts(root)
    if not lms:
        print(f"error: no LM Studio configs under {root}\n"
              f"       run lms-doctor.py, or pass --config-root / --lm-home",
              file=sys.stderr)
        return 2
    if not client.is_file():
        print(f"error: no client config at {client}", file=sys.stderr)
        return 2

    try:
        cfg = read_jsonc(client)
    except json.JSONDecodeError as e:
        print(f"error: {client} is not valid JSON/JSONC: {e}", file=sys.stderr)
        return 2

    models = cfg.get("providers", {}).get(a.provider, {}).get("models", {})
    if not models:
        print(f"error: no providers.{a.provider}.models in {client}", file=sys.stderr)
        return 2

    rows, mismatches, unset = [], [], []
    for key in sorted(models):
        want = lms.get(key, "<absent from LMS>")
        have = models[key].get("limit", {}).get("context")
        if want == "<absent from LMS>":
            rows.append((key, have, None, "no LMS config"))
            unset.append(key)
        elif want is None:
            rows.append((key, have, None, "LMS ctx unset (inherited)"))
            unset.append(key)
        elif have != want:
            rows.append((key, have, want, "MISMATCH"))
            mismatches.append(key)
        else:
            rows.append((key, have, want, "ok"))

    print(f"{'model':38} {'client':>9} {'lms':>9}  status")
    for key, have, want, status in rows:
        print(f"{key:38} {str(have):>9} {str(want) if want is not None else '-':>9}  {status}")

    # Models that exist in LM Studio but were never added to the client are
    # invisible to the loop above — an audit that iterates only client keys can
    # report "0 mismatches" while a tuned model cannot be selected at all.
    missing = [k for k in sorted(lms) if k not in models and lms[k] is not None]
    if missing:
        print(f"\n{len(missing)} model(s) in LM Studio but absent from the "
              f"client config:", file=sys.stderr)
        for k in missing:
            print(f"  {k}  (lms ctx {lms[k]})", file=sys.stderr)
        if not a.add_missing:
            print("  add them with --apply --add-missing", file=sys.stderr)

    if unset:
        print(f"\n{len(unset)} model(s) have no explicit LMS contextLength — "
              f"they inherit LM Studio's internal default and will drift after an "
              f"update. Pin them with sweep-context.py.", file=sys.stderr)

    if not mismatches and not (missing and a.add_missing):
        print(f"\n{len(rows) - len(unset)} pinned models in sync, 0 mismatches.")
        return 0

    if mismatches:
        print(f"\n{len(mismatches)} mismatch(es): {', '.join(mismatches)}", file=sys.stderr)
    if not (a.apply or a.dry_run):
        print("re-run with --apply to fix", file=sys.stderr)
        return 1

    if a.dry_run:
        print("dry run: no changes written")
        return 0

    shutil.copy2(client, client.with_suffix(client.suffix + ".pre-sync"))
    targets = list(mismatches)
    if a.add_missing:
        targets += missing
    for key in targets:
        want = lms[key]
        models.setdefault(key, {}).setdefault("limit", {})
        models[key]["limit"]["context"] = want
        models[key]["limit"]["input"] = max(0, want - a.input_headroom)
        models[key]["limit"]["output"] = a.output
    client.write_text(json.dumps(cfg, indent=2) + "\n")
    print(f"updated {len(targets)} model(s); backup at "
          f"{client.with_suffix(client.suffix + '.pre-sync')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
