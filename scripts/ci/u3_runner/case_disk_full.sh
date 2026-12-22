#!/usr/bin/env bash
# Case 3 of the U3 hosted-runner probe: too little room for the copy
# (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - The application lives on a small writable disk image mounted at
#   <home>/Applications (set up by setup.sh with an image size). The staging
#   folder is on the runner's main disk and holds the complete update, so
#   only the copy the product makes beside the application runs out of room.
# - The driver stands for the old application as in the normal case. The
#   product must fail the copy, write its reason, start nothing new and leave
#   the old application exactly as it was. The old application is then opened
#   and must start.
# - PASS requires: the driver did not relaunch; the product's own log names
#   its copy failure; the application path still holds the byte-identical old
#   application with a verifying seal; the staged update is still there (the
#   product removes it only when the copy is invalid, not when it failed);
#   and the old application opens. Free room on the image before and after is
#   evidence.

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

case_name=disk-full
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
[ -f "$U3_ROOT/mount" ] || u3_refuse "no disk image was mounted at the Applications folder"
[ "$(cat "$U3_ROOT/mount")" = "$U3_APPS" ] || u3_refuse "the disk image is not mounted where the application is"
[ "$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)" = "$OLD_VERSION" ] || u3_refuse "installed application is not the old one"

u3_isolation_on
trap 'u3_isolation_off' EXIT

free_kib() { LC_ALL=C /bin/df -k "$U3_APPS" | /usr/bin/awk 'NR == 2 { print $4 }'; }

before="$(u3_tree_digest "$U3_TARGET")"
free_before="$(free_kib)"
app_kib_on_image="$(/usr/bin/du -sk "$U3_TARGET" | /usr/bin/awk '{print $1}')"
out="$log_dir/driver.log"

bash "$here/drive.sh" none intact >"$out" 2>&1
outcome="$(LC_ALL=C /usr/bin/awk '$1 == "U3_PROBE_OUTCOME" { print $2; exit }' "$out")"
reason="$(LC_ALL=C /usr/bin/awk '$1 == "U3_PROBE_LAST_RESULT" { print $0; exit }' "$out" | /usr/bin/grep -o 'APP_UPDATE_[A-Z_]*')"
logged="$(LC_ALL=C /usr/bin/awk '$1 == "app" && $2 == "update:" { print $3 }' "$U3_LOG" 2>/dev/null | tr '\n' ' ' | sed 's/ $//')"
after="$(u3_tree_digest "$U3_TARGET")"
free_after="$(free_kib)"
state=complete
/usr/bin/codesign --verify --deep --strict "$U3_TARGET" >/dev/null 2>&1 || state=damaged
copies="$(ls -d "$U3_APPS"/.mobe.app.* 2>/dev/null | wc -l | tr -d ' ')"

rc=0
/usr/bin/open -n "$U3_TARGET" || rc=9
[ "$rc" = 0 ] && { u3_wait_until '[ "$(u3_app_count)" -ge 1 ]' 60 || rc=4; }
[ "$rc" = 0 ] && { u3_wait_until '[ -e "$U3_GUI_DIR/launch.url" ] || [ "$(u3_app_count)" = 0 ]' "$U3_START_BUDGET" || rc=1; }
[ "$rc" = 0 ] && { [ -e "$U3_GUI_DIR/launch.url" ] || rc=1; }
[ "$rc" = 0 ] && { u3_wait_until '[ ! -e "$U3_GUI_DIR/launch.url" ]' 120 || rc=2; }
apps="$(u3_app_count)"
u3_screenshot "$log_dir/window.png"
u3_stop_app

evidence="outcome=${outcome:-none} reason=${reason:-none} logged=${logged:-none} app=$state identical=$([ "$before" = "$after" ] && echo yes || echo no) leftovers=$copies staging=$(u3_list_dir "$U3_STAGING") app-kib=$app_kib_on_image free-kib=$free_before->$free_after open-rc=$rc app-count=$apps"
bad=""
case "$outcome" in
    RELAUNCHED) bad="$bad relaunched" ;;
    CONTINUE | CONTINUE_CLEANUP) ;;
    *) bad="$bad no-outcome" ;;
esac
[ "$reason" = APP_UPDATE_COPY_FAILED ] || bad="$bad reason-not-copy-failure"
[ "$state" = complete ] || bad="$bad app-$state"
[ "$before" = "$after" ] || bad="$bad app-changed"
[ "$copies" = 0 ] || bad="$bad leftovers=$copies"
[ "$rc" = 0 ] || bad="$bad old-app-open-rc=$rc"
if [ -n "$bad" ]; then
    u3_fail "$case_name" "$evidence failed:$bad"
    exit 1
fi
u3_pass "$case_name" "$evidence"
