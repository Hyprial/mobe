#!/usr/bin/env bash
# Prepare the real installation of a U3 hosted-runner case (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - What this installs is what a person gets: the real public install script of
#   the checked-out commit, in its offline mode, run against the offline seed
#   inside the old application. The receipt it writes names the wheel's version
#   and the seed's track, which is exactly what the product later compares the
#   staged update against. Nothing is written in place of the installer.
# - The application is put at the real user-level path <home>/Applications and
#   is not opened here: the old application must not run before the case
#   decides how it is started, because the first start installs, initializes
#   and registers the service, and the product refuses an update while an
#   application of that path runs.
# - Each case job gets its own machine, so this starts from an untouched
#   account; an existing application home, receipt or staging folder is
#   refused rather than reused. The single top-level installer is captured;
#   failure prints only the last 30 sanitized lines through u3_show_failure.
# - With a size given (`setup.sh <mebibytes>`), a writable disk image of that
#   size is created and mounted at <home>/Applications before anything is put
#   there, for the disk-full case. The image is sparse, so only what is
#   written to it takes room on the runner's disk. The mount point is recorded
#   in <U3_ROOT>/mount so the job can detach it afterwards.
# - Isolation of everything the application will start is switched on for the
#   whole job through launchd and switched off by the caller at the end.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

image_mib="${1:-}"

fail() { printf 'U3_SETUP_REFUSED %s\n' "$*" >&2; exit 2; }

u3_hosted_only || fail "hosted runner only"
u3_fixture_paths setup || exit 1
[ -f "$U3_ROOT/build.env" ] || fail "no build record"
. "$U3_ROOT/build.env"
[ ! -e "$U3_HOME/.mobe" ] || fail "an application home already exists"
[ ! -e "$U3_APPS" ] || fail "an Applications folder already exists"
[ ! -e "$U3_STAGING_PARENT" ] || fail "application support already exists"
[ ! -e "$U3_RECEIPT" ] || fail "an install receipt already exists"

/bin/mkdir -p "$U3_EVIDENCE"

old_app="$U3_ROOT/app-old/mobe.app"
new_app="$U3_ROOT/app-new/mobe.app"
[ "$(u3_plist_key "$old_app" MobeReleaseVersion)" = "$OLD_VERSION" ] || fail "old application keys"
[ "$(u3_plist_key "$new_app" MobeReleaseVersion)" = "$NEW_VERSION" ] || fail "new application keys"
[ "$(u3_plist_key "$new_app" MobeSourceCommit)" = "$NEW_COMMIT" ] || fail "new application commit"
/usr/bin/codesign --verify --deep --strict "$old_app" || fail "old application seal"
/usr/bin/codesign --verify --deep --strict "$new_app" || fail "new application seal"

if [ -n "$image_mib" ]; then
    case "$image_mib" in
        '' | *[!0-9]*) fail "image size must be a whole number of mebibytes" ;;
    esac
    [ ! -e "$U3_ROOT/applications.sparseimage" ] || fail "a disk image already exists"
    /bin/mkdir -p "$U3_APPS"
    /usr/bin/hdiutil create -quiet -type SPARSE -fs APFS -volname u3apps \
        -size "${image_mib}m" "$U3_ROOT/applications" || fail "could not create the disk image"
    /usr/bin/hdiutil attach -quiet -nobrowse -noautoopen -mountpoint "$U3_APPS" \
        "$U3_ROOT/applications.sparseimage" || fail "could not mount the disk image"
    printf '%s\n' "$U3_APPS" >"$U3_ROOT/mount"
    printf 'U3_SETUP_IMAGE mib=%s\n' "$image_mib"
fi

trap 'u3_isolation_off' EXIT
u3_isolation_on || fail "isolation could not be switched on"

install_log="$U3_EVIDENCE/installer.log"
[ -f "$U3_INSTALLER" ] && [ ! -L "$U3_INSTALLER" ] || fail "the top-level installer is missing"
/usr/bin/env -u XDG_CONFIG_HOME -u XDG_DATA_HOME -u XDG_BIN_HOME -u UV_TOOL_DIR -u UV_TOOL_BIN_DIR \
    -u UV_PYTHON_INSTALL_DIR -u UV_INSTALL_DIR \
    PATH=/usr/bin:/bin MOBE_NETWORK_ISOLATED=1 /bin/sh "$U3_INSTALLER" \
    --local-seed "$old_app/Contents/Resources/offline-seed" >"$install_log" 2>&1 || {
    u3_show_failure installer "$install_log"
    fail "the public installer did not complete"
}

u3_receipt_matches "$NEW_VERSION" "$TRACK" || fail "receipt does not name the wheel of the old application's seed"
u3_tool_python || fail "receipt names no interpreter"

/bin/mkdir -p "$U3_APPS"
/bin/cp -R "$old_app" "$U3_TARGET"
[ "$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)" = "$OLD_VERSION" ] || fail "installed application keys"
/usr/bin/codesign --verify --deep --strict "$U3_TARGET" || fail "installed application seal"

app_kib="$(/usr/bin/du -sk "$U3_TARGET" | /usr/bin/awk '{print $1}')"
free_kib="$(LC_ALL=C /bin/df -k "$U3_APPS" | /usr/bin/awk 'NR == 2 { print $4 }')"
printf 'U3_SETUP_OK old=%s new=%s app-kib=%s free-kib=%s image=%s\n' \
    "$OLD_VERSION" "$NEW_VERSION" "$app_kib" "$free_kib" "${image_mib:-none}"
