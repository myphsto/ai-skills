#!/usr/bin/env bash
# Sequential full-validation re-verify of fixed skills. Run ONLY when no other
# skillevaluator work is active (single GPU, two lms slots - one held by chat).
set -uo pipefail
cd "$(dirname "$0")/.."

PER_SKILL_TIMEOUT=45m
LOGDIR=reports/REVERIFY
mkdir -p "$LOGDIR" reports
LLM_URL="http://192.168.1.100:1234/v1/models"
printf 'skill\tfinished_utc\texit_code\tnote\n' > reports/reverify-results.tsv

DEFAULT_SKILLS=(
  linux-troubleshooting win11-admin linux-site-deployment linux-package-management
  linux-sysctl-tuning powershell-75-features linux-archive-integrity
  skill-installer github-pr-review linux-sysadmin linux-filesystem-snapshots
)
if [ "$#" -gt 0 ]; then SKILLS=("$@"); else SKILLS=("${DEFAULT_SKILLS[@]}"); fi

echo "reverify started $(date -u +%FT%TZ) - ${#SKILLS[@]} skills, sequential" | tee "$LOGDIR/run.log"
for name in "${SKILLS[@]}"; do
  log="$LOGDIR/$name.log"
  ok=0
  for probe in 1 2 3; do
    if curl -sf --max-time 5 "$LLM_URL" >/dev/null 2>&1; then ok=1; break; fi
    echo "[$name] lms unreachable (probe $probe/3), waiting 60s" | tee -a "$LOGDIR/run.log"
    sleep 60
  done
  if [ "$ok" -ne 1 ]; then
    printf '%s\t%s\tskipped\tllm_unreachable\n' "$name" "$(date -u +%FT%TZ)" >> reports/reverify-results.tsv
    continue
  fi
  echo "[$name] START $(date -u +%FT%TZ)" >> "$LOGDIR/run.log"
  start=$(date +%s)
  timeout --signal=TERM --kill-after=60 "$PER_SKILL_TIMEOUT" \
    scripts/skill-eval.sh "skills/$name" >"$log" 2>&1
  code=$?
  dur=$(( ( $(date +%s) - start ) / 60 ))
  report=$(ls -t "reports/$name"/skillevaluator-output-*.json 2>/dev/null | head -1)
  overall=""
  if [ -n "${report:-}" ] && [ -f "$report" ]; then
    overall=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("overall_status","?"))' "$report" 2>/dev/null || echo "?")
  fi
  note=""
  if [ "$code" -eq 124 ] || [ "$code" -eq 137 ]; then note="timeout"; fi
  printf '%s\t%s\t%s\tnote=%s overall=%s %sm\n' "$name" "$(date -u +%FT%TZ)" "$code" "${note:-ok}" "${overall:-?}" "$dur" >> reports/reverify-results.tsv
  echo "[$name] DONE $(date -u +%FT%TZ) exit=$code overall=${overall:-?} (${dur}m)" | tee -a "$LOGDIR/run.log"
done

echo "reverify finished $(date -u +%FT%TZ)" | tee -a "$LOGDIR/run.log"
column -t reports/reverify-results.tsv 2>/dev/null || cat reports/reverify-results.tsv
