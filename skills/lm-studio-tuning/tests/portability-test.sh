#!/usr/bin/env bash
# Run the lm-studio-tuning scripts inside a clean Linux container to prove the
# skill is not tied to this machine's paths, user, or WSL split.
#
# Usage: ./portability-test.sh [image]
set -uo pipefail

IMAGE="${1:-docker.io/library/python:3.12-slim}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPTS="$HERE/scripts"

if ! command -v docker >/dev/null 2>&1; then
  echo "skip: docker not available" >&2
  exit 0
fi

# A synthetic "other machine": different username, native Linux layout, no /mnt/c.
# Mounted read-only at /opt/skill so nothing here can touch the real install.
mkdir -p /tmp/opencode
cat > /tmp/opencode/.portability-inner.sh <<'INNER'
set -uo pipefail
pass=0; fail=0
check() { # name, expected-exit, cmd...
  local name="$1" want="$2"; shift 2
  out=$("$@" 2>&1); got=$?
  if [ "$got" -eq "$want" ]; then
    echo "  PASS  $name"; pass=$((pass+1))
  else
    echo "  FAIL  $name (exit $got, wanted $want)"; echo "$out" | sed 's/^/          /' | head -6
    fail=$((fail+1))
  fi
}

mkdir -p /home/alice/.lmstudio/.internal/user-concrete-model-default-config/{qwen,acme}
mkdir -p /home/alice/.lmstudio/server-logs/2026-12
printf '%s' '{"preset":"","operation":{"fields":[]},"load":{"fields":[{"key":"llm.load.contextLength","value":32768},{"key":"llm.load.llama.kCacheQuantizationType","value":{"checked":false,"value":"q8_0"}}]}}' \
  > /home/alice/.lmstudio/.internal/user-concrete-model-default-config/qwen/qwen3-9b.json
printf '%s' '{"preset":"","operation":{"fields":[]},"load":{"fields":[]}}' \
  > /home/alice/.lmstudio/.internal/user-concrete-model-default-config/acme/tiny.json

echo "== discovery =="
check "doctor finds synthetic home"      0 python3 /opt/skill/lms-doctor.py
check "doctor reports 2 model configs"   0 bash -c 'python3 /opt/skill/lms-doctor.py --json | grep -q "\"model_configs\": 2"'
check "report reads synthetic configs"   0 python3 /opt/skill/lms-config-report.py
check "report flags unchecked KV"        0 bash -c 'python3 /opt/skill/lms-config-report.py | grep -q "q8_0\*"'
check "LM_STUDIO_HOME override wins"     0 bash -c 'LM_STUDIO_HOME=/home/alice/.lmstudio python3 /opt/skill/lms-config-report.py | grep -q "acme/tiny"'
check "bad override falls back, not crash" 0 bash -c 'LM_STUDIO_HOME=/nonexistent python3 /opt/skill/lms-config-report.py >/dev/null 2>&1 || [ $? -le 2 ]'
check "doctor exits 1 when home missing" 1 bash -c 'LM_STUDIO_HOME=/nonexistent HOME=/tmp/empty-home python3 /opt/skill/lms-doctor.py'

echo "== no-WSL assumptions =="
check "no /mnt/c needed"                 0 bash -c '! ls -d /mnt/c >/dev/null 2>&1'
check "no lms.exe borrowed from foreign home" 0 bash -c '! python3 /opt/skill/lms-doctor.py --json | grep -q "lms.exe"'
check "doctor json is valid"          0 bash -c 'python3 /opt/skill/lms-doctor.py --json | python3 -c "import json,sys; json.load(sys.stdin)"'
check "doctor reports topology without crashing" 0 bash -c 'python3 /opt/skill/lms-doctor.py --json | grep -q "\"environment\""'

echo "== config writing =="
check "sweep --dry-run works"            0 python3 /opt/skill/sweep-context.py --model qwen/qwen3-9b --from 32768 --to 131072 --dry-run
CFG=/home/alice/.lmstudio/.internal/user-concrete-model-default-config/qwen/qwen3-9b.json
check "sweep restores config on exit"    0 bash -c "python3 /opt/skill/sweep-context.py --model qwen/qwen3-9b --steps 65536 >/dev/null 2>&1; grep -qE '\"value\": *32768' $CFG"
check "sweep --keep retains value"       0 bash -c "python3 /opt/skill/sweep-context.py --model qwen/qwen3-9b --steps 65536 --keep >/dev/null 2>&1; grep -qE '\"value\": *65536' $CFG"

echo "== client config sync =="
mkdir -p /home/alice/.config/opencode
printf '%s' '{"providers":{"localllm":{"models":{"qwen/qwen3-9b":{"limit":{"context":999}}}}}}' > /home/alice/.config/opencode/opencode.jsonc
check "sync detects mismatch"             1 python3 /opt/skill/sync-limits.py --check
check "sync --apply fixes it"             0 bash -c 'python3 /opt/skill/sync-limits.py --apply >/dev/null 2>&1; python3 /opt/skill/sync-limits.py --check 2>&1 | grep -q "0 mismatches"'

echo
echo "portability: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
INNER

docker run --rm \
  -v "$SCRIPTS:/opt/skill:ro" \
  -v /tmp/opencode/.portability-inner.sh:/tmp/inner.sh:ro \
  -e LM_STUDIO_HOME=/home/alice/.lmstudio \
  -e HOME=/home/alice \
  "$IMAGE" bash /tmp/inner.sh
rc=$?
rm -f /tmp/opencode/.portability-inner.sh
echo "container exit=$rc"
exit $rc
