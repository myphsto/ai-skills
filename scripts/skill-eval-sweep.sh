#!/usr/bin/env bash
# Sequential full-validation sweep over every skill in skills/, smallest first.
# One skill at a time on purpose: single GPU, two lms slots (one held by the
# chat session). Safe to rerun - each skill's report is overwritten; progress
# lands in reports/sweep-results.tsv plus per-skill logs under reports/SWEEP/.
set -uo pipefail
cd "$(dirname "$0")/.."

PER_SKILL_TIMEOUT=45m   # generous cap (observed 7-20 min); kills a stuck skill and moves on
LLM_URL="http://192.168.1.100:1234/v1/models"
RESULTS=reports/sweep-results.tsv
LOGDIR=reports/SWEEP
mkdir -p "$LOGDIR" reports
printf 'skill\tfinished_utc\texit_code\tnote\n' > "$RESULTS"
echo "sweep started $(date -u +%FT%TZ) - $(ls skills | wc -l) skills, sequential" | tee -a reports/SWEEP.log

# Smallest corpus first: early failures surface fast.
mapfile -t SKILLS < <(du -sb -- skills/*/ 2>/dev/null | sort -n | awk '{print $2}' | sed 's|/$||')
total=${#SKILLS[@]}
i=0
for skill in "${SKILLS[@]}"; do
  i=$((i+1))
  name=$(basename "$skill")
  log="$LOGDIR/$name.log"
  note=""

  ok=0
  for probe in 1 2 3; do
    if curl -sf --max-time 5 "$LLM_URL" >/dev/null 2>&1; then ok=1; break; fi
    echo "[$i/$total] $name: lms unreachable (probe $probe/3), waiting 60s" | tee -a reports/SWEEP.log
    sleep 60
  done
  if [ "$ok" -ne 1 ]; then
    printf '%s\t%s\tskipped\tllm_unreachable\n' "$name" "$(date -u +%FT%TZ)" >> "$RESULTS"
    continue
  fi

  echo "[$i/$total] $(date -u +%T) START $name" | tee -a reports/SWEEP.log
  start=$(date +%s)
  timeout --signal=TERM --kill-after=60 "$PER_SKILL_TIMEOUT" \
    scripts/skill-eval.sh "skills/$name" >"$log" 2>&1
  code=$?
  dur=$(( ( $(date +%s) - start ) / 60 ))

  if [ "$code" -eq 124 ] || [ "$code" -eq 137 ]; then note="timeout"; fi
  status=$(ls -t "reports/$name"/skillevaluator-output-*.json 2>/dev/null | head -1)
  overall=""
  if [ -n "${status:-}" ] && [ -f "$status" ]; then
    overall=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("overall_status","?"))' "$status" 2>/dev/null || echo "?")
  fi
  printf '%s\t%s\t%s\t%s\n' "$name" "$(date -u +%FT%TZ)" "$code" "${note:-ok}; overall=$overall; ${dur}m" >> "$RESULTS"
  echo "[$i/$total] $(date -u +%T) DONE $name exit=$code overall=${overall:-?} (${dur}m)" | tee -a reports/SWEEP.log
done

echo "sweep finished $(date -u +%FT%TZ)" | tee -a reports/SWEEP.log
column -t "$RESULTS" 2>/dev/null || cat "$RESULTS"
