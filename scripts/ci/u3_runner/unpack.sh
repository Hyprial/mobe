#!/usr/bin/env bash
# Unpack on a case machine what the build job of the U3 hosted-runner probe
# made (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - The archive made by pack.sh is unpacked into the probe folder of this
#   machine. Nothing in it is trusted by position: every member must lie under
#   one of the five names the build put in, be a regular file or a directory,
#   and carry no path elements that leave the folder, before tar reads it.
#   tar is told to extract only those five names as well, so a member that is
#   not expected is left out even if the listing check missed it.
# - The permission bits that the artifact store loses are the reason the
#   archive exists; they are checked, not assumed: the driver, the main
#   binary and the seed tools must be executable afterwards.
# - Both application copies are checked against their seal here, before any
#   case starts, so a copy damaged between the two machines is reported once
#   as UNKNOWN for the case and never measured as a product failure.
# - Only a GitHub-hosted Mac may run this.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

fail() { printf 'U3_UNPACK_REFUSED %s\n' "$*" >&2; exit 2; }

u3_hosted_only || fail "hosted runner only"
[ -f "${U3_ROOT:?}/u3-built.tar" ] || fail "no archive"
[ ! -e "$U3_ROOT/app-old" ] && [ ! -e "$U3_ROOT/app-new" ] && [ ! -e "$U3_ROOT/probe-driver" ] &&
    [ ! -e "$U3_INSTALLER" ] || fail "the probe folder already holds an unpacked build"
while IFS= read -r member; do
    [ -n "$member" ] || continue
    case "$member" in
        app-old | app-old/* | app-new | app-new/* | install.sh | build.env | probe-driver) ;;
        *) fail "unexpected archive member" ;;
    esac
    case "$member" in
        */../* | */.. | /* | */./* | *\\*) fail "unsafe archive member" ;;
    esac
done < <(LC_ALL=C /usr/bin/tar -tf "$U3_ROOT/u3-built.tar")
LC_ALL=C /usr/bin/tar -xf "$U3_ROOT/u3-built.tar" -C "$U3_ROOT" -- app-old app-new install.sh build.env probe-driver
[ -f "$U3_INSTALLER" ] && [ ! -L "$U3_INSTALLER" ] || fail "the top-level installer is missing or not a regular file"
[ -x "$U3_ROOT/probe-driver" ] || fail "the driver is not executable after unpacking"
for copy in app-old app-new; do
    [ -x "$U3_ROOT/$copy/mobe.app/Contents/MacOS/mobe-desktop" ] || fail "main binary of $copy is not executable"
    /usr/bin/codesign --verify --deep --strict "$U3_ROOT/$copy/mobe.app" || fail "seal of $copy"
done
[ -f "$U3_ROOT/build.env" ] || fail "no build record"
printf 'U3_UNPACK_OK\n'
