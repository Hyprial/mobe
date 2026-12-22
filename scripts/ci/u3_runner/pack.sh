#!/usr/bin/env bash
# Pack what the case jobs of the U3 hosted-runner probe need
# (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - A workflow artifact is stored as a zip and that loses the permission bits:
#   every file comes back readable only. The driver must stay executable and so
#   must the main binary of each application and the interpreter and uv in the
#   offline seed, which the public installer refuses otherwise. The five
#   inputs are therefore stored in one tar archive, which keeps them, and
#   unpacked by unpack.sh on the case machine.
# - The archive holds only the two application copies, one top-level installer,
#   the build record and the driver, each stored under its base name, so no path
#   outside the probe folder and no user name is carried in it.
# - The executable bits are required before packing, because packing keeps
#   what is there and cannot restore what the build did not set.
# - Only a GitHub-hosted Mac may run this.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

fail() { printf 'U3_PACK_REFUSED %s\n' "$*" >&2; exit 2; }

u3_hosted_only || fail "hosted runner only"
cd "$U3_ROOT"
for copy in app-old app-new; do
    [ -x "$copy/mobe.app/Contents/MacOS/mobe-desktop" ] || fail "main binary of $copy"
    [ -x "$copy/mobe.app/Contents/Resources/offline-seed/uv" ] || fail "seed uv of $copy"
    [ -x "$copy/mobe.app/Contents/Resources/offline-seed/python/bin/python3.12" ] || fail "seed interpreter of $copy"
done
[ -f "$U3_INSTALLER" ] && [ ! -L "$U3_INSTALLER" ] || fail "the top-level installer is missing or not a regular file"
[ -f build.env ] || fail "no build record"
[ -x probe-driver ] || fail "the driver is not executable"
[ ! -e u3-built.tar ] || fail "an archive already exists"
LC_ALL=C /usr/bin/tar -cf u3-built.tar -- app-old app-new install.sh build.env probe-driver
members="$(/usr/bin/tar -tf u3-built.tar | /usr/bin/grep -c . || true)"
[ "$members" -gt 5 ] || fail "the archive is incomplete"
printf 'U3_PACK_OK members=%s bytes=%s\n' "$members" "$(/usr/bin/stat -f %z u3-built.tar)"
