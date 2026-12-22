#!/usr/bin/env bash
# Case 5 of the U3 hosted-runner probe: nothing is staged
# (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - No driver and no staging folder: the old application is opened the way a
#   person opens it on a machine where nothing was ever staged. This is also
#   the one real first start of the installed application from `open` in this
#   probe without any update in play, so it shows that the public package
#   runs with this shell at all.
# - PASS requires: the application starts and loads its session; no folder or
#   file appears under app-update; the application path is byte-identical
#   before and after; the application is still the old version; exactly one
#   application runs.
# - The staging folder is removed before the start, so a leftover of an
#   earlier case cannot be mistaken for something the application created.
#   Its parent (Application Support/<bundle id>) is left as it is, and only
#   the app-update folder inside it is looked at, as the brief says.

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

case_name=nothing-staged
log_dir="$U3_EVIDENCE/$case_name"
/bin/mkdir -p "$log_dir"

u3_refuse() {
    u3_unknown "$case_name" "$*"
    exit 1
}

u3_hosted_only || u3_refuse "hosted runner only"
[ -f "$U3_ROOT/build.env" ] || u3_refuse "no build record"
. "$U3_ROOT/build.env"
[ -d "$U3_TARGET/Contents" ] || u3_refuse "no installed application"

u3_isolation_on
trap 'u3_isolation_off' EXIT

/bin/rm -rf "$U3_STAGING"
[ ! -e "$U3_STAGING" ] || u3_refuse "the staging folder could not be removed"
before="$(u3_tree_digest "$U3_TARGET")"
reasons_before=0
[ -f "$U3_LOG" ] && reasons_before="$(LC_ALL=C /usr/bin/awk '$1 == "app" && $2 == "update:" { count += 1 } END { print count + 0 }' "$U3_LOG")"

rc=0
/usr/bin/open -n "$U3_TARGET" || rc=9
[ "$rc" = 0 ] && { u3_wait_until '[ "$(u3_app_count)" -ge 1 ]' 60 || rc=4; }
[ "$rc" = 0 ] && { u3_wait_until '[ -e "$U3_GUI_DIR/launch.url" ] || [ "$(u3_app_count)" = 0 ]' "$U3_START_BUDGET" || rc=1; }
[ "$rc" = 0 ] && { [ -e "$U3_GUI_DIR/launch.url" ] || rc=1; }
[ "$rc" = 0 ] && { u3_wait_until '[ ! -e "$U3_GUI_DIR/launch.url" ]' 120 || rc=2; }
/bin/sleep 3
apps="$(u3_app_count)"
after="$(u3_tree_digest "$U3_TARGET")"
version="$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)"
reasons_after=0
[ -f "$U3_LOG" ] && reasons_after="$(LC_ALL=C /usr/bin/awk '$1 == "app" && $2 == "update:" { count += 1 } END { print count + 0 }' "$U3_LOG")"
u3_screenshot "$log_dir/window.png"
u3_stop_app

evidence="open-rc=$rc app=$apps version=$version app-update=$([ -e "$U3_STAGING" ] && echo "present:$(u3_list_dir "$U3_STAGING")" || echo absent) identical=$([ "$before" = "$after" ] && echo yes || echo no) update-reasons=$reasons_before->$reasons_after leftovers=$(ls -d "$U3_APPS"/.mobe.app.* 2>/dev/null | wc -l | tr -d ' ')"
bad=""
[ "$rc" = 0 ] || bad="$bad not-started(rc=$rc)"
[ "$apps" = 1 ] || bad="$bad app-count=$apps"
[ ! -e "$U3_STAGING" ] || bad="$bad app-update-appeared"
[ "$before" = "$after" ] || bad="$bad app-changed"
[ "$version" = "$OLD_VERSION" ] || bad="$bad version=$version"
[ "$reasons_after" = "$reasons_before" ] || bad="$bad update-ran"
if [ -n "$bad" ]; then
    u3_fail "$case_name" "$evidence failed:$bad"
    exit 1
fi
u3_pass "$case_name" "$evidence"
