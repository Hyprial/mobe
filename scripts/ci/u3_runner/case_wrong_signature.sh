#!/usr/bin/env bash
# Case 4 of the U3 hosted-runner probe: a staged application whose signature
# is wrong (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - 4a, with the driver: the staged application differs from its seal in one
#   byte. The product's own signature check must refuse it before any
#   identity decision is asked for, so the stand-in is never consulted.
# - 4b, with no driver: the installed application is opened the way a person
#   opens it, so the application's own unchanged first statement runs the
#   update with the real system operations and no stand-in at all. The staged
#   application is an intact ad hoc application; the real Team ID check must
#   refuse it, because an ad hoc signature carries no Team ID. This is the
#   only case in which the application's own main() starts the update.
# - In both the product must write its reason, start nothing new, keep the
#   old application byte-identical, and remove the staged update (the product
#   removes the staged application and the pending record together when the
#   copy it made is invalid). The old application is then opened and must
#   start.
# - The product appends its reason to one log. The number of reasons already
#   in that log is taken before each part and must have grown by the end, and
#   the last one must be the expected code; otherwise a part could pass on
#   the reason an earlier part wrote.
# - 4a runs first and 4b second on one machine. The application is stopped
#   between them; each part stages its own update.

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

case_name=wrong-signature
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

u3_isolation_on
trap 'u3_isolation_off' EXIT

u3_reason_count() {
    [ -f "$U3_LOG" ] || { printf '0'; return; }
    LC_ALL=C /usr/bin/awk '$1 == "app" && $2 == "update:" { count += 1 } END { print count + 0 }' "$U3_LOG"
}

u3_last_reason() {
    LC_ALL=C /usr/bin/awk '$1 == "app" && $2 == "update:" { last = $3 } END { print last }' "$U3_LOG"
}

u3_leftover_count() { ls -d "$U3_APPS"/.mobe.app.* 2>/dev/null | wc -l | tr -d ' '; }

u3_open_old() {
    local budget=$1 rc=0
    /usr/bin/open -n "$U3_TARGET" || return 9
    u3_wait_until '[ "$(u3_app_count)" -ge 1 ]' 60 || return 4
    u3_wait_until '[ -e "$U3_GUI_DIR/launch.url" ] || [ "$(u3_app_count)" = 0 ]' "$budget" || return 1
    [ -e "$U3_GUI_DIR/launch.url" ] || return 1
    u3_wait_until '[ ! -e "$U3_GUI_DIR/launch.url" ]' 120 || return 2
    return 0
}

u3_verdict() {
    local label=$1 expected=$2 before=$3 reasons_before=$4 outcome=$5 driver_reason=$6 budget=$7
    local after state leftovers staging reasons_after last rc=0 apps
    after="$(u3_tree_digest "$U3_TARGET")"
    state=complete
    /usr/bin/codesign --verify --deep --strict "$U3_TARGET" >/dev/null 2>&1 || state=damaged
    leftovers="$(u3_leftover_count)"
    staging="$(u3_list_dir "$U3_STAGING")"
    reasons_after="$(u3_reason_count)"
    last="$(u3_last_reason)"

    u3_open_old "$budget" || rc=$?
    apps="$(u3_app_count)"
    u3_screenshot "$log_dir/$label-window.png"
    u3_stop_app

    evidence="$label outcome=${outcome:-none} driver-reason=${driver_reason:-none} logged=$last reasons=$reasons_before->$reasons_after app=$state identical=$([ "$before" = "$after" ] && echo yes || echo no) leftovers=$leftovers staging=$staging open-rc=$rc app-count=$apps"
    bad=""
    [ "$outcome" != RELAUNCHED ] || bad="$bad relaunched"
    [ "$reasons_after" -gt "$reasons_before" ] || bad="$bad no-new-reason-logged"
    [ "$last" = "$expected" ] || bad="$bad reason-is-$last"
    [ "$state" = complete ] || bad="$bad app-$state"
    [ "$before" = "$after" ] || bad="$bad app-changed"
    [ "$leftovers" = 0 ] || bad="$bad leftovers=$leftovers"
    [ ! -e "$U3_STAGING/mobe.app" ] || bad="$bad staged-app-left"
    [ ! -e "$U3_STAGING/pending.json" ] || bad="$bad pending-left"
    u3_target_is "$OLD_VERSION" || bad="$bad not-old-version"
    [ "$rc" = 0 ] || bad="$bad old-app-open-rc=$rc"
    if [ -n "$bad" ]; then
        u3_fail "$case_name" "$evidence failed:$bad"
        return 1
    fi
    u3_pass "$case_name" "$evidence"
}

rc_all=0

before="$(u3_tree_digest "$U3_TARGET")"
reasons_before="$(u3_reason_count)"
out="$log_dir/4a-driver.log"
bash "$here/drive.sh" none damaged >"$out" 2>&1
outcome="$(LC_ALL=C /usr/bin/awk '$1 == "U3_PROBE_OUTCOME" { print $2; exit }' "$out")"
driver_reason="$(LC_ALL=C /usr/bin/awk '$1 == "U3_PROBE_LAST_RESULT" { print $0; exit }' "$out" | /usr/bin/grep -o 'APP_UPDATE_[A-Z_]*')"
[ -n "$outcome" ] || { u3_unknown "$case_name" "4a: the driver gave no outcome: $(/usr/bin/grep -o 'APP_UPDATE_[A-Z_]*' "$out" | /usr/bin/head -n 1)"; rc_all=1; }
[ -n "$outcome" ] && { u3_verdict 4a APP_UPDATE_SIGNATURE_INVALID "$before" "$reasons_before" "$outcome" "${driver_reason:-none}" "$U3_START_BUDGET" || rc_all=1; }

before="$(u3_tree_digest "$U3_TARGET")"
reasons_before="$(u3_reason_count)"
out="$log_dir/4b-app.log"
if ! bash "$here/stage.sh" intact >"$out" 2>&1; then
    u3_unknown "$case_name" "4b: could not stage the intact update: $(/usr/bin/grep -o 'U3_STAGE_REFUSED' "$out" | /usr/bin/head -n 1)"
    exit 1
fi
u3_verdict 4b APP_UPDATE_TEAM_INVALID "$before" "$reasons_before" "" none "$U3_RESTART_BUDGET" || rc_all=1

exit "$rc_all"
