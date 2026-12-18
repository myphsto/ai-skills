#!/usr/bin/env bash
# Run a reverify batch only after no skillevaluator work is active (single GPU,
# two lms slots - one held by the chat session). Waits up to ~2h.
set -uo pipefail
cd "$(dirname "$0")/.."

for ((i=1; i<=360; i++)); do
  if ! pgrep -f 'skillevaluator validate|skill-eval\.sh|skill-eval-reverify' >/dev/null 2>&1; then break; fi
  sleep 20
done
if pgrep -f 'skillevaluator validate|skill-eval\.sh|skill-eval-reverify' >/dev/null 2>&1; then
  echo "$(date -u +%FT%TZ) validation still active after wait ceiling - NOT starting queued batch" >&2
  exit 1
fi

exec scripts/skill-eval-reverify.sh "$@"
