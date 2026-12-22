#!/usr/bin/env bash
# Drive the launch-time update of the U3 hosted-runner probe through the real
# product code (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - The driver is the ignored test of the launcher crate. It stands for the
#   old application: the product's own first statement in main() calls the
#   same function with the real system operations, so a swap driven here is
#   the product's swap except for the signing identity decision and for who
#   calls it. That the application's own main() starts it is NOT covered and
#   is reported as UNKNOWN.
# - The update is staged first by stage.sh, then this shell is replaced by
#   the driver (exec), so the pid of this script is the driver's pid: a
#   caller that parks it and sends SIGKILL kills the driver itself and
#   leaves no shell behind that could continue or clean up. A kill that
#   reaches the driver is therefore the same as a kill that reaches the old
#   application's first statement.
# - The driver is started with an environment reduced to what it needs. The
#   U3_PROBE_* variables are the only inputs; MOBE_HOME and
#   MOBE_SHELL_LAUNCHER are absent because the product skips the update when
#   either is present. The driver's standard output is the evidence; the
#   driver never fails on purpose, so an outcome is read from it and never
#   inferred from the exit status.
# - Usage: drive.sh <pause> <staged>. <pause> is none or the name of the
#   point the driver parks at (COPY, VERIFY, BEFORE_SWAP, AFTER_SWAP);
#   <staged> is passed to stage.sh (intact or damaged).

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

pause="${1:-none}"
staged="${2:-intact}"

fail() { printf 'U3_DRIVE_REFUSED %s\n' "$*" >&2; exit 2; }

u3_hosted_only || fail "hosted runner only"
u3_fixture_paths drive || exit 1
[ -x "${U3_PROBE_BIN:?}" ] || fail "no driver binary"
case "$pause" in
    none | COPY | VERIFY | BEFORE_SWAP | AFTER_SWAP) ;;
    *) fail "unknown pause point" ;;
esac
case "$staged" in
    intact | damaged) ;;
    *) fail "unknown staged state" ;;
esac

bash "$here/stage.sh" "$staged"
. "$U3_ROOT/build.env"

pause_env=()
[ "$pause" = none ] || pause_env=("U3_PROBE_PAUSE_$pause=1")

exec /usr/bin/env -i \
    PATH=/usr/bin:/bin \
    HOME="$U3_HOME" \
    U3_PROBE_STAGING="$U3_STAGING" \
    U3_PROBE_TARGET="$U3_TARGET" \
    U3_PROBE_RECEIPT="$U3_RECEIPT" \
    U3_PROBE_LOG="$U3_LOG" \
    U3_PROBE_VERSION="$NEW_VERSION" \
    U3_PROBE_COMMIT="$NEW_COMMIT" \
    U3_PROBE_TRACK="$TRACK" \
    ${pause_env[@]+"${pause_env[@]}"} \
    "$U3_PROBE_BIN" app_update::runner_probe::hosted_runner_swaps_a_real_bundle \
    --exact --ignored --nocapture --test-threads=1
