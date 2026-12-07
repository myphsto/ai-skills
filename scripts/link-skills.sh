#!/usr/bin/env bash
# Link each skill in this repo into ~/.agents/skills as an individual entry,
# so other tools can install their own skills alongside. Safe to re-run:
# existing links are never rewritten (rewriting leaves a window where the link
# dangles and scanning tools see missing skills); anything already present is
# left alone and reported on stderr. Works on Linux and Windows Git Bash
# ($HOME resolves to the real home dir on both; ln -s needs Developer Mode).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
src="$root/skills"
dest="$HOME/.agents/skills"

if [ -L "$dest" ]; then
  echo "error: $dest is a symlink; make it a real directory first, tools write their own skills into it directly" >&2
  exit 1
fi
mkdir -p "$dest"

for d in "$src"/*/; do
  [ -d "$d" ] || continue
  name="${d%/}"
  name="${name##*/}"
  link="$dest/$name"
  if [ -L "$link" ]; then
    [ "$(readlink -f "$link")" = "$(readlink -f "${d%/}")" ] || echo "skip $name: linked elsewhere, leaving it alone ($(readlink "$link"))" >&2
    continue
  fi
  if [ -e "$link" ]; then
    echo "skip $name: exists and is not a symlink, leaving it alone" >&2
    continue
  fi
  ln -s "${d%/}" "$link"
done

echo "Linked skills from $src -> $dest"
