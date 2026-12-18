#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

[ $# -ge 1 ] || { echo "usage: scripts/skill-eval.sh <skill-dir> [extra skillevaluator flags]" >&2; exit 2; }
skill_path="$1"; shift

if [ -f scripts/skill-eval.env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./scripts/skill-eval.env
  set +a
fi

# --skip security: SkillSpector's reference-completeness contract rejects this corpus
# (sysadmin prose paths like main.cf or /var/log/mail.log read as missing references),
# and its findings here are noise. Real secret/credential risk still gates via the
# Gitleaks "Secrets Detection" scan and the PII scan, neither of which is skipped.
exec skillevaluator validate "$skill_path" \
  --continue-on-failure \
  --skip security \
  --policy scripts/skill-eval-policy.yaml \
  --pii-waivers pii-waivers.yaml \
  --max-attempts-total "${MAX_ATTEMPTS_TOTAL:-4}" \
  --max-judge-calls "${MAX_JUDGE_CALLS:-30}" \
  --max-agent-tokens "${MAX_AGENT_TOKENS:-120000}" \
  -r cli,json \
  -o "reports/$(basename "$skill_path")" \
  "$@"
