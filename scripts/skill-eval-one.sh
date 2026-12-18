#!/usr/bin/env bash
# Full revalidation of one or more named skills (sequential, lms-probed).
set -uo pipefail
cd "$(dirname "$0")/.."
exec scripts/skill-eval-reverify.sh "$@"
