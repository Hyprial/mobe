#!/usr/bin/env bash
# Run one case of the U3 hosted-runner probe (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - `cases.sh <case>` starts the script of that case and returns its exit
#   status. Each case prints its own `RESULT <case> <PASS|FAIL|UNKNOWN>`
#   line(s) and returns 0 only when every one of them is PASS; a case that
#   cannot run prints UNKNOWN and returns 1.
# - The case script runs in a child shell, so a case that stops early cannot
#   skip the isolation switch-off: every case script switches the isolation
#   on itself and switches it off on exit.
# - An unknown case name is UNKNOWN, never silently accepted.
# - The start time is recorded once here and exported as U3_CASE_STARTED, so
#   a case with several parts can tell before each part whether it still fits
#   in the job and report the parts it cannot reach instead of being cut off.

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

U3_CASE_STARTED="$(u3_now)"
export U3_CASE_STARTED

case_name="${1:-}"

case "$case_name" in
    normal | killed | disk-full | wrong-signature | nothing-staged) ;;
    *)
        u3_unknown "${case_name:-none}" "unknown case"
        exit 1
        ;;
esac

script="$here/case_$(printf '%s' "$case_name" | tr -- - _).sh"
[ -f "$script" ] || { u3_unknown "$case_name" "no script for this case"; exit 1; }
bash "$script"
