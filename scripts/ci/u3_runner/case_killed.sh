#!/usr/bin/env bash
# Case 2 of the U3 hosted-runner probe: the driver is killed with SIGKILL
# midway (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - Four kill points run in sequence on one machine: COPY (before the copy
#   starts), VERIFY (after the copy was accepted), BEFORE_SWAP (record
#   written, after the last process check) and AFTER_SWAP (bundles exchanged,
#   before `open`). The product copies with a child process and waits for it,
#   so a kill while the copy is running cannot be placed from outside; COPY
#   is the nearest point that can be placed exactly and is reported as such.
# - Between two points the application path, everything the product puts
#   beside it (old and new copies, the record, the lock) and the staging
#   folder are removed and the old application is put back. The application
#   home, the installed CLI and the registered service stay, as they stay for
#   a person who opens the application again after a crash.
# - The kill reaches the driver's own process. The driver replaced the shell
#   that staged the update, so nothing is left that could finish or undo the
#   update on the driver's behalf. What a kill leaves behind is written down
#   and never repaired: whether it blocks the application, and whether it
#   blocks the next update, is what this case measures.
# - After each kill the application is opened the way a person opens it
#   (`open`), so its own unchanged first statement decides. It is then
#   stopped and opened once more with the staging folder as the kill left
#   it, which answers whether a later update still happens.
# - After the COPY point only, the driver is run once more with no pause,
#   once those two opens are checked and the application is stopped. At COPY
#   the driver had taken the install lock and was killed before it made its
#   copy, so the kill leaves the lock of a dead process. That lock is what
#   the application meets that is opened first, through its own first
#   statement, and what the second driver run meets if the lock is still
#   there: the product reads the process number and start time in the lock's
#   `owner`, sees that the holder is gone and takes the lock over. This
#   script removes nothing before the second run and waits for nothing to
#   age; the line before it prints what was left. The second run must report
#   RELAUNCHED and leave the new version at the application path, no lock
#   and no `.mobe.app.new.*`; otherwise the COPY point fails.
#   drive.sh stages the update again before every run, so what is proved is
#   that a later update runs after the kill, from a staging folder written
#   anew: whether the first opens left the staged update in place is printed
#   with them, not assumed. The other three points keep their reporting.
# - PASS requires, for every point: after the kill the application path holds
#   a complete bundle whose seal verifies (old or new, never missing or
#   damaged), and the application opens from it. For COPY it also requires
#   the second driver run above. What else remains is evidence, not a
#   verdict: the verdict on leftovers belongs to the lead.
# - One RESULT line per kill point, all sharing the case name `killed`.
# - The job ends after 45 minutes. A point whose every wait ran to its budget
#   would need up to U3_POINT_WORST seconds (1310 with the budgets in lib.sh:
#   reaching the pause 240, a start 60 + 540 + 65, a stop 40, a second start
#   60 + 200 + 65, a stop 40); the COPY point up to U3_POINT_WORST +
#   U3_COPY_RETRY_WORST more (985) for its second driver run: a stop 40
#   before it, the driver itself up to U3_DRIVER_BUDGET (240), then what an
#   `open` by the driver costs, a start 60 + 540 + 65 and a stop 40. The
#   driver budget is an estimate, not a measurement: a driver that needs
#   longer is killed, and the COPY point reports that instead of waiting.
#   Four such points do not fit, and the runner would end the job without a
#   word about the points not reached. So before each point the time already
#   spent plus that worst case is compared with U3_CASE_WINDOW, the 40
#   minutes left of the job after unpacking and installing: a point that
#   cannot fit is reported UNKNOWN out of time, with the seconds left,
#   instead of being cut off in silence. In the worst case that is one
#   complete point and three UNKNOWN; normally a point takes one or two
#   minutes and all four run. A point that needs its full budget is itself a
#   finding; the lines before it say which wait ran out.

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

case_name=killed
log_dir="$U3_EVIDENCE/$case_name"
/bin/mkdir -p "$log_dir"

u3_refuse() {
    u3_unknown "$case_name" "$*"
    exit 1
}

u3_hosted_only || u3_refuse "hosted runner only"
[ -d "${U3_ROOT:?}/app-old/mobe.app" ] || u3_refuse "no built application"
[ -f "$U3_ROOT/build.env" ] || u3_refuse "no build record"
. "$U3_ROOT/build.env"
[ -x "${U3_PROBE_BIN:?}" ] || u3_refuse "no driver binary"
[ -d "$U3_TARGET/Contents" ] || u3_refuse "no installed application"
[ -n "${U3_CASE_STARTED:-}" ] || u3_refuse "no case start time"

trap 'u3_isolation_off' EXIT
u3_isolation_on || u3_refuse "isolation could not be switched on"

u3_version_word() {
    case "$1" in
        "$OLD_VERSION") printf 'old' ;;
        "$NEW_VERSION") printf 'new' ;;
        *) printf '%s' "${1:-none}" ;;
    esac
}

u3_target_state() {
    local version
    if [ ! -d "$U3_TARGET/Contents" ]; then printf 'missing'; return; fi
    version="$(u3_version_word "$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)")"
    if /usr/bin/codesign --verify --deep --strict "$U3_TARGET" >/dev/null 2>&1; then
        printf 'complete-%s' "$version"
    else
        printf 'damaged-%s' "$version"
    fi
}

u3_beside_count() {
    local pattern=$1 name count=0
    for name in "$U3_APPS"/.mobe.app.*; do
        [ -e "$name" ] || continue
        case "$(basename "$name")" in $pattern) count=$((count + 1)) ;; esac
    done
    printf '%s' "$count"
}

u3_present() { [ -e "$1" ] && printf 'present' || printf 'absent'; }

u3_leftovers() {
    printf 'new-copies=%s old-copies=%s record=%s previous-record=%s lock=%s staging=%s' \
        "$(u3_beside_count "$U3_NEW_PREFIX*")" \
        "$(u3_beside_count "$U3_OLD_PREFIX*")" \
        "$(u3_present "$U3_APPS/$U3_NOTE_NAME")" \
        "$(u3_present "$U3_APPS/$U3_PREVIOUS_NOTE_NAME")" \
        "$(u3_present "$U3_APPS/$U3_LOCK_NAME")" \
        "$(u3_list_dir "$U3_STAGING")"
}

u3_reset() {
    local name
    u3_stop_app
    /bin/rm -rf "$U3_STAGING" "$U3_TARGET"
    for name in "$U3_APPS"/.mobe.app.*; do
        [ -e "$name" ] || continue
        /bin/rm -rf "$name"
    done
    /bin/cp -R "$U3_ROOT/app-old/mobe.app" "$U3_TARGET"
    [ "$(u3_target_state)" = complete-old ]
}

u3_open_and_wait() {
    local budget=$1 rc=0
    U3_GRANT_END=not-opened
    U3_GRANT_SECONDS=""
    /usr/bin/open -n "$U3_TARGET" || return 9
    u3_session_wait "$budget" || rc=$?
    [ "$rc" = 0 ] && [ "$(u3_app_count)" = 1 ] || { [ "$rc" = 0 ] && rc=3; return "$rc"; }
    return "$rc"
}

u3_probe_word() {
    LC_ALL=C /usr/bin/awk -v key="$2" '$1 == key { print $2; exit }' "$1"
}

u3_probe_seconds() {
    LC_ALL=C /usr/bin/awk -v label="$2" '$1 == "U3_PROBE_SECONDS" && $2 == label { print $3; exit }' "$1"
}

u3_probe_reason() {
    LC_ALL=C /usr/bin/awk '$1 == "U3_PROBE_LAST_RESULT" { print $0; exit }' "$1" | /usr/bin/grep -o 'APP_UPDATE_[A-Z_]*'
}

U3_DRIVER_BUDGET=240
U3_COPY_RETRY_WORST=$(( U3_STOP_BUDGET + U3_DRIVER_BUDGET + 60 + U3_START_BUDGET + 65 + U3_STOP_BUDGET ))

u3_retry_after_copy() {
    local out="$log_dir/COPY-retry.log" retry_pid retry_rc=0 outcome reason rc=0 bad=""
    printf 'NOTE %s COPY retry before: target=%s %s\n' "$case_name" "$(u3_target_state)" "$(u3_leftovers)"
    u3_stop_app
    bash "$here/drive.sh" none intact >"$out" 2>&1 &
    retry_pid=$!
    if ! u3_wait_until_fast "! kill -0 "$retry_pid" 2>/dev/null" "$U3_DRIVER_BUDGET"; then
        kill -9 "$retry_pid" 2>/dev/null || true
        wait "$retry_pid" 2>/dev/null || true
        retry_rc=137
    else
        wait "$retry_pid"; retry_rc=$?
    fi
    outcome="$(u3_probe_word "$out" U3_PROBE_OUTCOME)"
    if [ "${outcome:-none}" = RELAUNCHED ]; then
        u3_session_wait "$U3_START_BUDGET" || rc=$?
    fi
    reason="$(u3_probe_reason "$out")"
    printf 'NOTE %s COPY retry outcome=%s reason=%s lock-printed=%s seconds copy=%s codesign=%s gatekeeper=%s open=%s\n' \
        "$case_name" "${outcome:-none}" "${reason:-none}" "$(u3_probe_word "$out" U3_PROBE_LOCK)" \
        "$(u3_probe_seconds "$out" copy)" "$(u3_probe_seconds "$out" codesign)" "$(u3_probe_seconds "$out" gatekeeper)" "$(u3_probe_seconds "$out" open)"
    [ "$retry_rc" = 0 ] || bad="$bad driver-exit=$retry_rc"
    [ "${outcome:-none}" = RELAUNCHED ] || bad="$bad retry-outcome=${outcome:-none}(reason=${reason:-none})"
    if [ "${outcome:-none}" = RELAUNCHED ]; then
        printf 'NOTE %s COPY retry app=%s running=%s target=%s grant=%s %s\n' \
            "$case_name" "$(u3_app_count)" "$(u3_version_word "$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)")" "$(u3_target_state)" "$(u3_grant_word)" "$(u3_leftovers)"
        u3_screenshot "$log_dir/COPY-retry-window.png"
    fi
    u3_stop_app
    U3_RETRY_EVIDENCE="retry[outcome=${outcome:-none} reason=${reason:-none} exit=$retry_rc gui-rc=$rc(grant-$(u3_grant_word)) running-after=$(u3_version_word "$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)") target-after=$(u3_target_state) $(u3_leftovers)]"
    u3_target_is "$NEW_VERSION" || bad="$bad retry-version=$(u3_version_word "$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)")"
    [ ! -e "$U3_APPS/$U3_LOCK_NAME" ] || bad="$bad retry-lock-left"
    [ "$(u3_beside_count "$U3_NEW_PREFIX*")" = 0 ] || bad="$bad retry-new-copies=$(u3_beside_count "$U3_NEW_PREFIX*")"
    U3_RETRY_BAD="$bad"
    return 0
}

failed=no
first=yes
for point in COPY VERIFY BEFORE_SWAP AFTER_SWAP; do
    out="$log_dir/$point.log"
    worst="$U3_POINT_WORST"
    [ "$point" != COPY ] || worst=$(( U3_POINT_WORST + U3_COPY_RETRY_WORST ))
    if [ "$(( $(u3_now) - U3_CASE_STARTED + worst ))" -gt "$U3_CASE_WINDOW" ]; then
        printf 'NOTE %s %s out-of-time spent=%ss of %ss\n' "$case_name" "$point" "$(( $(u3_now) - U3_CASE_STARTED ))" "$U3_CASE_WINDOW"
        u3_unknown "$case_name" "$point: out of time, $(( U3_CASE_WINDOW - ($(u3_now) - U3_CASE_STARTED) )) s of the 40 minutes left and a point needs up to $worst s"
        failed=yes
        continue
    fi
    if [ "$first" = yes ]; then
        first=no
        [ "$(u3_target_state)" = complete-old ] || { u3_unknown "$case_name" "$point: no complete old application to start from"; failed=yes; continue; }
    else
        u3_reset || { u3_unknown "$case_name" "$point: could not restore the old application"; failed=yes; continue; }
    fi

    bash "$here/drive.sh" "$point" intact >"$out" 2>&1 &
    driver=$!
    if ! u3_wait_until_fast "/usr/bin/grep -q 'U3_PROBE_PAUSED $point' '$out'" "$U3_PAUSE_BUDGET"; then
        /bin/kill -9 "$driver" 2>/dev/null || true
        wait "$driver" 2>/dev/null || true
        u3_unknown "$case_name" "$point: driver never reached the pause point: $(/usr/bin/grep -c . "$out") lines, $(/usr/bin/grep -o 'APP_UPDATE_[A-Z_]*' "$out" | /usr/bin/head -n 1)"
        failed=yes
        continue
    fi
    /bin/kill -9 "$driver" 2>/dev/null || true
    wait "$driver" 2>/dev/null || true
    gone=no
    [ -z "$(ps -o pid= -p "$driver" 2>/dev/null)" ] && gone=yes

    after_kill="$(u3_target_state)"
    left="$(u3_leftovers)"
    printf 'NOTE %s %s after-kill driver-gone=%s target=%s %s\n' "$case_name" "$point" "$gone" "$after_kill" "$left"

    bad=""
    case "$after_kill" in
        complete-old | complete-new) ;;
        *) bad="$bad target-$after_kill" ;;
    esac

    rc=0
    u3_open_and_wait "$U3_START_BUDGET" || rc=$?
    running="$(u3_version_word "$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)")"
    apps="$(u3_app_count)"
    printf 'NOTE %s %s first-open rc=%s app=%s running=%s lock=%s grant=%s %s\n' \
        "$case_name" "$point" "$rc" "$apps" "$running" "$(u3_present "$U3_APPS/$U3_LOCK_NAME")" "$(u3_grant_word)" "$(u3_leftovers)"
    [ "$rc" = 0 ] || bad="$bad first-open-rc=$rc"
    [ "$apps" = 1 ] || bad="$bad first-open-app-count=$apps"
    u3_screenshot "$log_dir/$point-first-open.png"
    u3_stop_app

    rc2=0
    u3_open_and_wait "$U3_RESTART_BUDGET" || rc2=$?
    again="$(u3_version_word "$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)")"
    printf 'NOTE %s %s second-open rc=%s running=%s target=%s grant=%s %s\n' \
        "$case_name" "$point" "$rc2" "$again" "$(u3_target_state)" "$(u3_grant_word)" "$(u3_leftovers)"
    u3_stop_app

    evidence="$point: target=$after_kill first-open=$running(rc=$rc) second-open=$again(rc=$rc2) after-kill[$left]"
    if [ "$point" = COPY ]; then
        U3_RETRY_BAD=""
        U3_RETRY_EVIDENCE=""
        u3_retry_after_copy
        evidence="$evidence $U3_RETRY_EVIDENCE"
        [ -z "$U3_RETRY_BAD" ] || bad="$bad $U3_RETRY_BAD"
    fi
    if [ -n "$bad" ]; then
        u3_fail "$case_name" "$evidence failed:$bad"
        failed=yes
    else
        u3_pass "$case_name" "$evidence"
    fi
done

[ "$failed" = no ] || exit 1
