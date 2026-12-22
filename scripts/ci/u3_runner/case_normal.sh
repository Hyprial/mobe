#!/usr/bin/env bash
# Case 1 of the U3 hosted-runner probe: a normal swap (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - The driver stands for the old application: it stages nothing itself but
#   runs the product's update with the real system operations, the real
#   exchange and the real `open`. `open` starts the unchanged application from
#   the application path with an empty environment, and from there everything
#   is the product's: the first start, the service, the daemon, the GUI and
#   the removal of the old copy once the GUI page has loaded.
# - "The GUI session loaded" is proved twice: the product's own handoff file
#   appeared under the application home and was consumed while exactly one
#   application ran (the webview opened the session), and the old copy, the
#   record and the staging folder are gone, which the product does only after
#   the session page finished loading.
# - That the new application has HOME although `open` ran with an empty
#   environment is proved by what only an application with a user home can
#   leave: the application home directory it creates, the GUI runtime folder
#   under it, and the product's log in the user's Library.
# - Timings are the driver's own measurements of the real tools it ran: the
#   copy, the signature verification, the open, and how long the real Team ID
#   and Gatekeeper check took to refuse the ad hoc copy (its outcome is
#   measured and ignored for the accepted copy).

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

case_name=normal
log_dir="$U3_EVIDENCE/$case_name"
/bin/mkdir -p "$log_dir"

u3_refuse() {
    u3_unknown "$case_name" "$*"
    exit 1
}

u3_hosted_only || u3_refuse "hosted runner only"
[ -f "$U3_ROOT/build.env" ] || u3_refuse "no build record"
. "$U3_ROOT/build.env"
[ -x "${U3_PROBE_BIN:?}" ] || u3_refuse "no driver binary"
[ -d "$U3_TARGET/Contents" ] || u3_refuse "no installed application"
[ ! -e "$U3_APPS/$U3_LOCK_NAME" ] || u3_refuse "a lock is already present"

u3_isolation_on
trap 'u3_isolation_off' EXIT

out="$log_dir/driver.log"
seconds() { LC_ALL=C /usr/bin/awk -v label="$1" '$1 == "U3_PROBE_SECONDS" && $2 == label { print $3; exit }' "$out"; }

bash "$here/drive.sh" none intact >"$out" 2>&1
outcome="$(LC_ALL=C /usr/bin/awk '$1 == "U3_PROBE_OUTCOME" { print $2; exit }' "$out")"
outcome_after="$(LC_ALL=C /usr/bin/awk '$1 == "U3_PROBE_OUTCOME" { print $4; exit }' "$out")"
driver_reason="$(LC_ALL=C /usr/bin/awk '$1 == "U3_PROBE_LAST_RESULT" { print $0; exit }' "$out" | /usr/bin/grep -o 'APP_UPDATE_[A-Z_]*')"
identity="$(LC_ALL=C /usr/bin/awk '$1 == "U3_PROBE_IDENTITY" { print $3; exit }' "$out")"
driver_lock="$(LC_ALL=C /usr/bin/awk '$1 == "U3_PROBE_LOCK" { print $2; exit }' "$out")"
printf 'NOTE %s driver outcome=%s after=%ss reason=%s identity=%s lock-after-driver=%s seconds copy=%s codesign=%s gatekeeper=%s open=%s\n' \
    "$case_name" "${outcome:-none}" "${outcome_after:-?}" "${driver_reason:-none}" "${identity:-none}" "${driver_lock:-?}" \
    "$(seconds copy)" "$(seconds codesign)" "$(seconds gatekeeper)" "$(seconds open)"

if [ "$outcome" != RELAUNCHED ]; then
    u3_fail "$case_name" "driver outcome ${outcome:-none} reason=${driver_reason:-none} identity=${identity:-none}"
    exit 1
fi

u3_old_left() { ls -d "$U3_APPS"/.mobe.app.old.* 2>/dev/null | /usr/bin/grep -c . || true; }

rc=0
u3_wait_until '[ "$(u3_app_count)" -ge 1 ]' 60 || rc=4
[ "$rc" = 0 ] && { u3_wait_until '[ -e "$U3_GUI_DIR/launch.url" ] || [ "$(u3_app_count)" = 0 ]' "$U3_START_BUDGET" || rc=1; }
[ "$rc" = 0 ] && { [ -e "$U3_GUI_DIR/launch.url" ] || rc=1; }
[ "$rc" = 0 ] && { u3_wait_until '[ ! -e "$U3_GUI_DIR/launch.url" ]' 120 || rc=2; }
cleanup_rc=1
[ "$rc" = 0 ] && { u3_wait_until '[ "$(u3_old_left)" = 0 ] && [ ! -e "$U3_APPS/$U3_NOTE_NAME" ]' 60 && cleanup_rc=0; }
/bin/sleep 3
apps="$(u3_app_count)"
version="$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)"
old_copies="$(u3_old_left)"
new_copies="$(ls -d "$U3_APPS"/.mobe.app.new.* 2>/dev/null | wc -l | tr -d ' ')"
record=absent
[ -e "$U3_APPS/$U3_NOTE_NAME" ] && record=present
lock=absent
[ -d "$U3_APPS/$U3_LOCK_NAME" ] && lock=present
daemon=0
u3_cli daemon status --json && daemon=1
u3_screenshot "$log_dir/window.png"

evidence="app=$apps version=$version gui=$([ "$rc" = 0 ] && echo loaded || echo "rc=$rc") cleanup=$([ "$cleanup_rc" = 0 ] && echo done || echo pending) old-copies=$old_copies new-copies=$new_copies record=$record lock=$lock staging=$(u3_list_dir "$U3_STAGING") daemon=$daemon app-home=$([ -d "$U3_APP_HOME" ] && echo present || echo absent) gui-dir=$([ -d "$U3_GUI_DIR" ] && echo present || echo absent) log=$([ -f "$U3_LOG" ] && echo present || echo absent)"
bad=""
[ "$rc" = 0 ] || bad="$bad gui-not-loaded(rc=$rc)"
[ "$apps" = 1 ] || bad="$bad app-count=$apps"
[ "$version" = "$NEW_VERSION" ] || bad="$bad version=$version"
[ "$old_copies" = 0 ] || bad="$bad old-copy-left"
[ "$new_copies" = 0 ] || bad="$bad new-copy-left"
[ "$record" = absent ] || bad="$bad record-left"
[ "$lock" = absent ] || bad="$bad lock-left"
[ "$(u3_list_dir "$U3_STAGING")" = absent ] || bad="$bad staging-left"
[ "$daemon" = 1 ] || bad="$bad daemon-silent"
[ -d "$U3_APP_HOME" ] || bad="$bad no-app-home"
[ -d "$U3_GUI_DIR" ] || bad="$bad no-gui-dir"
[ -f "$U3_LOG" ] || bad="$bad no-log"

if [ -n "$bad" ]; then
    u3_fail "$case_name" "$evidence failed:$bad"
    exit 1
fi
u3_pass "$case_name" "$evidence"
