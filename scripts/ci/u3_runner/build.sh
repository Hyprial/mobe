#!/usr/bin/env bash
# Build the one application of the U3 hosted-runner probe (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - Build P is the unchanged product code of the checked-out commit, built in
#   place from the checkout the way the packaging script builds it: legal
#   notices from packaging/legal/dmg, an internal-track offline seed made by
#   the repository's own seed tool, then `cargo tauri build` with the version
#   injected from the VERSION file through desktop-version-config (the
#   desktop manifest states no version; without the injection tauri-cli
#   refuses). Tauri signs ad hoc through its `signingIdentity` "-" and no
#   other identity is ever used. No tracked file is changed; the seed and
#   license directories are ignored build inputs and the last check proves
#   the tracked tree is still the checked-out commit.
# - The built bundle carries no MobeReleaseVersion, MobeSourceCommit or
#   MobeTrack key: writing them is a separate slice. This script adds the
#   three keys to each of its two copies and signs each copy ad hoc as a
#   whole afterwards, because a change after signing invalidates the seal.
#     old   one step below VERSION on the internal track with the zero commit,
#           which is the oldest version number the product accepts there (an
#           internal version must end in +g<first seven of its commit>).
#     new   the version, commit and track of the wheel in the seed, read from
#           the sealed seed manifest, because the product applies an update
#           only to a version and track the receipt names as installed.
# - Output: <U3_ROOT>/app-old/mobe.app, <U3_ROOT>/app-new/mobe.app,
#   <U3_ROOT>/install.sh from the checkout, and <U3_ROOT>/build.env.
# - The offline seed and licenses used to build the bundle are removed from
#   the checkout after copying the app and before checking the source tree.
# - Only a GitHub-hosted Mac may run this, on the commit the runner checked
#   out; anything else is refused before a tool is started.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/lib.sh"

fail() { printf 'U3_BUILD_REFUSED %s\n' "$*" >&2; exit 2; }

[ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] || fail "Darwin arm64 only"
u3_hosted_only || fail "hosted runner only"
[ -n "${GITHUB_WORKSPACE:-}" ] && [ -n "${GITHUB_SHA:-}" ] || fail "no checkout identity"
cd "$GITHUB_WORKSPACE" || fail "no checkout"
[ "$(git rev-parse HEAD)" = "$GITHUB_SHA" ] || fail "source is not the pushed commit"
[ -z "$(git status --porcelain --untracked-files=normal)" ] || fail "source tree is not clean"
[ ! -e "$U3_HOME/.mobe" ] || fail "an application home already exists"
[ ! -e "$U3_APPS" ] || fail "an Applications folder already exists"
expected_id=$(u3_config_bundle_id) || { u3_unknown build "desktop bundle ID missing or invalid"; exit 1; }
[ ! -e "$U3_SUPPORT/$expected_id" ] || fail "application support already exists"
[ ! -e "$U3_RECEIPT" ] || fail "an install receipt already exists"

/bin/mkdir -p "$U3_ROOT" "$U3_EVIDENCE"
/bin/chmod 700 "$U3_ROOT"

base_version="$(cat VERSION)"
case "$base_version" in
    *[!0-9.]* | '' | .* | *. | *..*) fail "VERSION is not a dotted number" ;;
esac
old_base="$(printf '%s\n' "$base_version" | /usr/bin/awk -F. '{ $NF = $NF - 1; print }' OFS=.)"
case "$old_base" in
    *[!0-9.]*) fail "VERSION has no step below it" ;;
esac
old_version="${old_base}+g0000000"
app="clients/native/src-tauri/target/release/bundle/macos/mobe.app"
seed="clients/native/src-tauri/offline-seed"

rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal
uv python install 3.12
uv sync --locked --no-install-project --python 3.12
cargo install tauri-cli --version 2.12.2 --locked --root "$RUNNER_TEMP/tauri"
export PATH="$RUNNER_TEMP/tauri/bin:$HOME/.cargo/bin:$PATH"
export MOBE_SEED_BUILD_PATH="$PATH"

/bin/cp -R packaging/legal/dmg clients/native/src-tauri/licenses
MOBE_RELEASE_TRACK="$U3_TRACK" uv run --no-project --python 3.12 python -B \
    packaging/clients/offline_seed/candidate.py stage "$PWD/$seed" "$GITHUB_SHA"
new_commit="$(u3_json_value "$seed/manifest.json" sourceCommit)"
new_track="$(u3_json_value "$seed/manifest.json" track)"
[ "$new_commit" = "$GITHUB_SHA" ] || fail "seed commit differs from the source"
[ "$new_track" = "$U3_TRACK" ] || fail "seed is not on the internal track"
new_version="${base_version}+g${new_commit:0:7}"

version_config="$(uv run --no-project --python 3.12 python \
    scripts/build/client_packaging_manifest.py desktop-version-config macos "$base_version")"
(
    cd clients/native/src-tauri
    CI=true cargo tauri build --bundles app \
        --config ../../../packaging/clients/tauri.macos.bundle.json \
        --config "$version_config" -- --locked
)
u3_bundle_paths build "$app" || exit 1
/usr/bin/codesign --verify --deep --strict "$app"
[ -x "$app/Contents/MacOS/mobe-desktop" ] || fail "bundle has no main binary"
[ -d "$app/Contents/Resources/offline-seed" ] || fail "bundle has no offline seed"

/bin/mkdir "$U3_ROOT/app-old" "$U3_ROOT/app-new" || fail "cannot create bundle wrappers"
/bin/cp -R "$app" "$U3_ROOT/app-old/mobe.app" || fail "cannot copy old bundle"
/bin/cp -R "$app" "$U3_ROOT/app-new/mobe.app" || fail "cannot copy new bundle"
/bin/cp "$GITHUB_WORKSPACE/install.sh" "$U3_INSTALLER" || fail "cannot copy the public installer"
/bin/rm -rf "$seed" clients/native/src-tauri/licenses || fail "cannot remove build-only inputs"
[ -z "$(git status --porcelain --untracked-files=normal)" ] || fail "tracked source changed during the build"

u3_set_keys "$U3_ROOT/app-old/mobe.app" "$old_version" 0000000000000000000000000000000000000000 "$U3_TRACK" ||
    fail "cannot write the old version keys"
u3_set_keys "$U3_ROOT/app-new/mobe.app" "$new_version" "$new_commit" "$new_track" ||
    fail "cannot write the new version keys"
for copy in app-old app-new; do
    u3_sign_adhoc "$U3_ROOT/$copy/mobe.app" || fail "ad hoc signing of $copy failed"
    /usr/bin/codesign --verify --deep --strict "$U3_ROOT/$copy/mobe.app" || fail "cannot verify $copy seal"
done

app_kib="$(/usr/bin/du -sk "$U3_ROOT/app-old/mobe.app" | /usr/bin/awk '{print $1}')"
printf 'OLD_VERSION=%s\nNEW_VERSION=%s\nNEW_COMMIT=%s\nTRACK=%s\nBASE_VERSION=%s\nAPP_KIB=%s\n' \
    "$old_version" "$new_version" "$new_commit" "$new_track" "$base_version" "$app_kib" >"$U3_ROOT/build.env"
printf 'U3_BUILD_OK old=%s new=%s track=%s app-kib=%s\n' "$old_version" "$new_version" "$new_track" "$app_kib"
