#!/usr/bin/env bash
# Detached watcher: waits for the full sweep to finish, then auto-launches the
# reverify batch. Single GPU / two lms slots - this is what keeps them serial.
set -uo pipefail
cd "$(dirname "$0")/.."

MAX_POLLS=720   # 20s * 720 = ~4h ceiling before giving up
for ((i=1; i<=MAX_POLLS; i++)); do
  if grep -q "sweep finished" reports/SWEEP.log; then break; fi
  sleep 20
done

if ! grep -q "sweep finished" reports/SWEEP.log; then
  echo "$(date -u +%FT%TZ) sweep did not finish within ${MAX_POLLS} polls - NOT launching reverify (check reports/SWEEP.log)" | tee -a reports/AUTO.log
  exit 1
fi

sleep 30   # let the last skill release its lms slots before we take them back
setsid nohup scripts/skill-eval-reverify.sh > reports/REVERIFY.nohup.log 2>&1 < /dev/null &
echo "$(date -u +%FT%TZ) sweep done -> reverify auto-launched (pid=$!)" | tee -a reports/AUTO.log
