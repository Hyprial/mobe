#!/usr/bin/env bash
# Stage an update for the U3 hosted-runner probe in the folder the product
# reads (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - The staged application is the built new application, copied into the real
#   staging folder (<home>/Library/Application Support/<bundle id>/app-update)
#   with mode 700, with a pending record in the product's strict schema. The
#   record's dmgSha256 is the digest of the staged application's offline seed
#   manifest: the product checks only that it is 64 lowercase hex characters,
#   and in this test no disk image exists.
# - With the argument `damaged` the last byte of the staged application's main
#   binary is flipped, so the bundle differs from its seal in exactly one byte
#   and only the signature check can tell. The size is checked to be
#   unchanged and the byte to be flipped, because the shell of macOS 3.2 does
#   not know the \x escape of printf.
# - Staging replaces whatever staging folder exists. The installed
#   application must still be the old one, so an update is never staged over
#   an application that already has the new version.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

staged="${1:-intact}"

fail() { printf 'U3_STAGE_REFUSED %s\n' "$*" >&2; exit 2; }

u3_hosted_only || fail "hosted runner only"
[ -d "${U3_ROOT:?}/app-new/mobe.app" ] || fail "no built application"
[ -f "$U3_ROOT/build.env" ] || fail "no build record"
case "$staged" in
    intact | damaged) ;;
    *) fail "unknown staged state" ;;
esac
. "$U3_ROOT/build.env"
[ -d "$U3_TARGET/Contents" ] || fail "no installed application"
[ "$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)" = "$OLD_VERSION" ] || fail "installed application is not the old one"
[ ! -L "$U3_STAGING_PARENT" ] || fail "the staging parent is a symbolic link"

/bin/rm -rf "$U3_STAGING"
/bin/mkdir -p "$U3_STAGING_PARENT"
/bin/chmod 700 "$U3_STAGING_PARENT"
/bin/mkdir -p "$U3_STAGING"
/bin/chmod 700 "$U3_STAGING"
/bin/cp -R "$U3_ROOT/app-new/mobe.app" "$U3_STAGING/mobe.app"

if [ "$staged" = damaged ]; then
    binary="$U3_STAGING/mobe.app/Contents/MacOS/mobe-desktop"
    size="$(/usr/bin/stat -f %z "$binary")"
    last=$(( size - 1 ))
    byte=$(/usr/bin/xxd -p -s "$last" -l 1 "$binary")
    flipped="$(printf '%02x' "$(( 0x$byte ^ 0xff ))")"
    /usr/bin/printf "$(printf '\\%03o' "$(( 0x$byte ^ 0xff ))")" |
        dd of="$binary" bs=1 seek="$last" conv=notrunc 2>/dev/null
    [ "$(/usr/bin/stat -f %z "$binary")" = "$size" ] || fail "damaging changed the size"
    [ "$(/usr/bin/xxd -p -s "$last" -l 1 "$binary")" = "$flipped" ] || fail "could not damage the staged application"
    /usr/bin/codesign --verify --deep --strict "$U3_STAGING/mobe.app" >/dev/null 2>&1 &&
        fail "the damaged staged application still passes the signature check"
fi

digest="$(u3_digest "$U3_STAGING/mobe.app/Contents/Resources/offline-seed/manifest.json")"
u3_write_pending "$NEW_VERSION" "$NEW_COMMIT" "$TRACK" "$digest"
[ -f "$U3_STAGING/pending.json" ] || fail "no pending record"
[ "$(u3_plist_key "$U3_STAGING/mobe.app" MobeReleaseVersion)" = "$NEW_VERSION" ] || fail "staged application keys"
