#!/bin/bash
# Reproducible, isolated iOS .app bundle packaging pipeline for Mobe mobile shell.
# Decisions (W4c feat/mobile-packaging-verify, 2026-12-07):
# - Deployment target 16.0 (2026-12-20, #1373 follow-up): iOS shares the
#   Safari 16 WebKit floor with macOS 13 so the shared GUI has one WebKit floor.
#   scripts/ci/gui-webview-floor.json records it and
#   scripts/ci/check_gui_webview_floor.mjs rejects GUI web APIs above it; see
#   docs/guides/frontend-components.md. Lower MOBE_IOS_MIN_VERSION only together
#   with that floor.
# - Enforces explicit MOBE_IOS_OUT (rejecting $HOME and any ancestor of $HOME)
#   and target mode (simulator or device) while keeping CARGO_TARGET_DIR,
#   GOCACHE, GOMODCACHE, GOTELEMETRY=off, XDG_CACHE_HOME, XDG_CONFIG_HOME, and
#   TMPDIR isolated under MOBE_IOS_OUT.
# - Aligns default MinimumOSVersion and IPHONEOS_DEPLOYMENT_TARGET to 16.0,
#   builds and verifies gui/dist, builds Go libmobe_tailcat_mobile.a via
#   scripts/build/build-tailcat-mobile.sh ios, cross-compiles Rust Tauri 2.12.3
#   mobile binary (--features tauri/custom-protocol) statically linked with
#   libmobe_tailcat_mobile.a and Apple frameworks, assembles Mobe.app with
#   Info.plist (CFBundleIdentifier=app.mobe.mobile), PkgInfo, and gui/dist
#   assets, runs plutil/codesign/file/otool verification, and emits manifest.json.
# - Follows the KP-100 repository signing-isolation policy: this packaging script
#   performs ad-hoc signing only (codesign --force --sign -), refuses any
#   MOBE_IOS_SIGN_IDENTITY input other than empty or "-", and never touches a
#   developer certificate in the local keychain.
# - Simulator builds carry the entitlements Xcode's "Sign to Run Locally" gives
#   them (#1385, 2026-12-20): application-identifier and keychain-access-groups for
#   FAKETEAMID.app.mobe.mobile, linked into the __TEXT,__entitlements section
#   only. Without them every SecItemAdd in the mobile vault fails with
#   errSecMissingEntitlement (-34018) and pairing stops at 导入引介码. Like Xcode,
#   the ad-hoc signature itself carries no entitlements: SpringBoard refuses to
#   launch an ad-hoc simulator app whose signature claims application-identifier
#   (probe run 50514236937). Device builds keep plain ad-hoc signing (KP-100).
# - The MOBE_IOS_SIGN_IDENTITY check and every other platform-independent
#   argument check run before the host check ("uname -s" must be Darwin), so
#   the fail-closed message is the same on macOS and on a Linux CI host
#   (PR #426, gate/pytest (2), 2026-12-08).
# - Info.plist declares an empty UILaunchScreen dictionary (#1353, 2026-12-20).
#   Without a launch screen iOS treats the app as legacy and letterboxes it at
#   320x480; an empty dictionary (iOS 14+) is enough for a hand-assembled bundle
#   without a storyboard. The build fails if plutil cannot extract it.
# - NSCameraUsageDescription (#1478, 2026-12-20): the phone scans the pairing QR
#   code with the WebView camera (getUserMedia); iOS terminates an app that opens
#   the camera without this string. The build fails if plutil cannot extract it.
#   en.lproj and zh-Hans.lproj carry the same reason so the system prompt follows
#   the phone's language (#2527, 2026-12-24); other languages fall back to English.
# - The name shown on the phone is lowercase mobe (owner decision 2026-12-24).
#   Mobe.app, Mobe.xcarchive and the executable keep their file names: users never
#   see them and the upload and check workflows address them by path.
# - TestFlight (owner approved 2026-12-20): the app-store mode builds the same
#   device bundle, adds the App Store keys (DT* SDK keys, UILaunchScreen,
#   orientations, UIRequiredDeviceCapabilities and an AppIcon compiled by actool
#   from clients/native/src-tauri/icons/icon.png with its alpha removed), takes
#   CFBundleShortVersionString from MOBE_IOS_MARKETING_VERSION and
#   CFBundleVersion from MOBE_IOS_BUILD_NUMBER, and wraps the ad-hoc bundle in
#   Mobe.xcarchive, re-signed ad hoc with the keychain entitlements of team
#   MOBE_IOS_TEAM_ID, with an ExportOptions.plist (app-store-connect, upload,
#   manual signing with the "mobe CI App Store" profile, internal TestFlight
#   only). It still signs ad hoc only and reads no credential:
#   .github/workflows/testflight.yml installs the distribution certificate and
#   profile and runs xcodebuild -exportArchive, which
#   re-signs and uploads with the App Store Connect API key. Export compliance
#   keys come from APP_STORE_EXPORT_COMPLIANCE in ios-package/app-store.sh.
# - The app version comes from VERSION (owner ruling 2026-12-20): no
#   tauri*.conf.json states one; client_packaging_manifest.py
#   desktop-version-config ios turns VERSION into X.Y.Z, which the cargo build
#   gets as TAURI_CONFIG and simulator and device builds use as
#   CFBundleShortVersionString (app-store mode keeps MOBE_IOS_MARKETING_VERSION,
#   which testflight.yml derives from the same file).
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd -- "$SCRIPT_DIR/../.." && pwd)"

usage() {
    cat <<'EOF'
usage:
  MOBE_IOS_OUT=<dir> scripts/build/package-ios-app.sh [simulator|device]
  MOBE_IOS_OUT=<dir> MOBE_IOS_MARKETING_VERSION=<x.y.z> MOBE_IOS_BUILD_NUMBER=<n[.n[.n]]> \
      scripts/build/package-ios-app.sh app-store

required environment variables:
  MOBE_IOS_OUT             isolated output and cache directory (must not be $HOME or its ancestor)

optional environment variables:
  GO_BIN                   Go 1.27.4 binary (default: go)
  CARGO_BIN                Cargo binary (default: cargo)
  RUSTC_BIN                Rustc binary (default: rustc)
  CARGO_HOME               Cargo home/registry cache directory (inherited if unset)
  GOMODCACHE               Go module cache directory (default: $MOBE_IOS_OUT/go-mod)
  MOBE_IOS_SIGN_IDENTITY   only empty or "-" (ad-hoc) is accepted; any other value fails closed
  MOBE_IOS_MIN_VERSION     Minimum iOS deployment target (default: 16.0)
  MOBE_SKIP_GUI_BUILD      Set to 1 to reuse an already built gui/dist directory
  MOBE_IOS_MARKETING_VERSION  app-store only: CFBundleShortVersionString (three integers)
  MOBE_IOS_BUILD_NUMBER       app-store only: CFBundleVersion (one to three integers, increasing)
  MOBE_IOS_TEAM_ID            app-store only: 10-character Apple team ID for the entitlements and export
  MOBE_IOS_PROFILE_NAME       app-store only: App Store profile name for the export (default: mobe CI App Store)
EOF
}

fail() {
    printf 'package-ios-app: %s\n' "$*" >&2
    exit 1
}

need() {
    command -v "$1" >/dev/null 2>&1 || fail "missing required tool: $1"
}

validate_isolated_out() {
    local raw_out="$1"
    local caller_home="${HOME:-}"
    local py_home
    py_home="$(mktemp -d)"
    local rc=0
    env HOME="$py_home" PYTHONDONTWRITEBYTECODE=1 python3 - "$raw_out" "$caller_home" <<'PY' || rc=$?
import os
import sys

raw_out, home = sys.argv[1], sys.argv[2]
out_path = os.path.realpath(os.path.abspath(raw_out))
if out_path == os.sep:
    sys.exit("MOBE_IOS_OUT must not be filesystem root")
if home:
    home_path = os.path.realpath(os.path.abspath(home))
    if out_path == home_path or home_path.startswith(out_path + os.sep):
        sys.exit(f"MOBE_IOS_OUT must not equal or contain HOME ({home_path}): {out_path}")
PY
    rm -rf "$py_home"
    return "$rc"
}

run_python() {
    env HOME="$ISOLATED_HOME" PYTHONDONTWRITEBYTECODE=1 python3 "$@"
}

source "$SCRIPT_DIR/ios-package/app-store.sh"

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
    usage
    exit 0
fi

TARGET_MODE="${1:-simulator}"
case "$TARGET_MODE" in
    simulator)
        SDK_NAME="iphonesimulator"
        RUST_TARGET="aarch64-apple-ios-sim"
        TAILCAT_SUBDIR="ios-iphonesimulator-arm64"
        SUPPORTED_PLATFORM="iPhoneSimulator"
        ;;
    device|app-store)
        SDK_NAME="iphoneos"
        RUST_TARGET="aarch64-apple-ios"
        TAILCAT_SUBDIR="ios-iphoneos-arm64"
        SUPPORTED_PLATFORM="iPhoneOS"
        ;;
    *)
        fail "unsupported iOS target mode: $TARGET_MODE (expected: simulator, device or app-store)"
        ;;
esac

MARKETING_VERSION=""
BUILD_NUMBER="1"
TEAM_ID=""
PROFILE_NAME=""
if [[ "$TARGET_MODE" == "app-store" ]]; then
    MARKETING_VERSION="${MOBE_IOS_MARKETING_VERSION:-}"
    BUILD_NUMBER="${MOBE_IOS_BUILD_NUMBER:-}"
    [[ "$MARKETING_VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || \
        fail "app-store mode needs MOBE_IOS_MARKETING_VERSION as three integers (x.y.z), got: '$MARKETING_VERSION'"
    [[ "$BUILD_NUMBER" =~ ^[1-9][0-9]*(\.(0|[1-9][0-9]*)){0,2}$ ]] || \
        fail "app-store mode needs MOBE_IOS_BUILD_NUMBER as one to three integers, got: '$BUILD_NUMBER'"
    TEAM_ID="${MOBE_IOS_TEAM_ID:-}"
    [[ "$TEAM_ID" =~ ^[A-Z0-9]{10}$ ]] || \
        fail "app-store mode needs MOBE_IOS_TEAM_ID as the 10-character Apple team ID, got: '$TEAM_ID'"
    PROFILE_NAME="${MOBE_IOS_PROFILE_NAME:-mobe CI App Store}"
    [[ "$PROFILE_NAME" =~ ^[A-Za-z0-9][A-Za-z0-9\ ._-]{0,63}$ ]] || \
        fail "app-store mode needs MOBE_IOS_PROFILE_NAME as a plain profile name, got: '$PROFILE_NAME'"
fi

OUT="${MOBE_IOS_OUT:-}"
[[ -n "$OUT" ]] || fail "MOBE_IOS_OUT is required and must point to an isolated directory"

need python3
validate_isolated_out "$OUT" || fail "unsafe MOBE_IOS_OUT: $OUT"
[[ -z "${MOBE_IOS_SIGN_IDENTITY:-}" || "${MOBE_IOS_SIGN_IDENTITY}" == "-" ]] || \
    fail "package-ios-app supports ad-hoc signing (-) only"

[[ "$(uname -s)" == "Darwin" ]] || fail "iOS packaging requires macOS with full Xcode"

GO_BIN="${GO_BIN:-go}"
CARGO_BIN="${CARGO_BIN:-cargo}"
RUSTC_BIN="${RUSTC_BIN:-rustc}"
MIN_IOS_VERSION="${MOBE_IOS_MIN_VERSION:-16.0}"

need xcodebuild
need xcrun
need codesign
need otool
need plutil
need file
need shasum
need "$GO_BIN"
need "$CARGO_BIN"
need "$RUSTC_BIN"

xcodebuild -version >/dev/null 2>&1 || fail "full Xcode is required for iOS packaging"
xcrun --sdk "$SDK_NAME" --show-sdk-path >/dev/null 2>&1 || fail "missing iOS SDK: $SDK_NAME"

mkdir -p "$OUT"
OUT="$(cd -- "$OUT" && pwd)"

export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$OUT/cargo-target}"
export GOCACHE="${GOCACHE:-$OUT/go-cache}"
export GOMODCACHE="${GOMODCACHE:-$OUT/go-mod}"
export GOENV="$OUT/go-env"
export GOTELEMETRY="off"
export GOTELEMETRYDIR="$OUT/go-telemetry"
export XDG_CACHE_HOME="$OUT/xdg-cache"
export XDG_CONFIG_HOME="$OUT/xdg-config"
export npm_config_cache="$OUT/npm-cache"
export IPHONEOS_DEPLOYMENT_TARGET="$MIN_IOS_VERSION"
export TMPDIR="$OUT/tmp"
ISOLATED_HOME="$OUT/home"
ISOLATED_GO_HOME="$OUT/go-home"
mkdir -p "$CARGO_TARGET_DIR" "$GOCACHE" "$GOMODCACHE" "$GOTELEMETRYDIR" "$XDG_CACHE_HOME" "$XDG_CONFIG_HOME" "$npm_config_cache" "$ISOLATED_HOME" "$ISOLATED_GO_HOME" "$TMPDIR"

TAURI_VERSION_CONFIG="$(run_python "$ROOT/scripts/build/client_packaging_manifest.py" desktop-version-config ios "$ROOT/VERSION")"
if [[ "$TARGET_MODE" != "app-store" ]]; then
    MARKETING_VERSION="$(printf '%s' "$TAURI_VERSION_CONFIG" | run_python -c 'import json, sys; print(json.load(sys.stdin)["version"])')"
fi

if [[ "${MOBE_SKIP_GUI_BUILD:-0}" != "1" ]]; then
    need npm
    npm --prefix "$ROOT/gui" run build
    npm --prefix "$ROOT/gui" run verify:production-copy
fi
[[ -f "$ROOT/gui/dist/index.html" ]] || fail "missing built frontend asset: $ROOT/gui/dist/index.html"

TAILCAT_OUT="$OUT/tailcat"
env MOBE_MOBILE_OUT="$TAILCAT_OUT" \
    GO_BIN="$GO_BIN" \
    CARGO_BIN="$CARGO_BIN" \
    RUSTC_BIN="$RUSTC_BIN" \
    HOME="$ISOLATED_GO_HOME" \
    GOCACHE="$GOCACHE" \
    GOMODCACHE="$GOMODCACHE" \
    GOENV="$GOENV" \
    GOTELEMETRY="off" \
    GOTELEMETRYDIR="$GOTELEMETRYDIR" \
    XDG_CACHE_HOME="$XDG_CACHE_HOME" \
    XDG_CONFIG_HOME="$XDG_CONFIG_HOME" \
    IPHONEOS_DEPLOYMENT_TARGET="$MIN_IOS_VERSION" \
    "$SCRIPT_DIR/build-tailcat-mobile.sh" ios

TAILCAT_DIR="$TAILCAT_OUT/stripped/$TAILCAT_SUBDIR"
TAILCAT_LIB="$TAILCAT_DIR/libmobe_tailcat_mobile.a"
[[ -f "$TAILCAT_LIB" ]] || fail "missing built Go iOS static archive: $TAILCAT_LIB"

ENTITLEMENTS_RUSTFLAGS=""
if [[ "$TARGET_MODE" == "simulator" ]]; then
    ENTITLEMENTS="$OUT/Mobe-Simulated.entitlements"
    cat > "$ENTITLEMENTS" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>application-identifier</key>
    <string>FAKETEAMID.app.mobe.mobile</string>
    <key>keychain-access-groups</key>
    <array>
        <string>FAKETEAMID.app.mobe.mobile</string>
    </array>
</dict>
</plist>
PLIST
    plutil -lint "$ENTITLEMENTS" >/dev/null
    ENTITLEMENTS_RUSTFLAGS=" -C link-arg=-Wl,-sectcreate,__TEXT,__entitlements,$ENTITLEMENTS"
fi

env CARGO_TARGET_DIR="$CARGO_TARGET_DIR" \
    TAURI_CONFIG="$TAURI_VERSION_CONFIG" \
    RUSTC="$RUSTC_BIN" \
    IPHONEOS_DEPLOYMENT_TARGET="$MIN_IOS_VERSION" \
    RUSTFLAGS="-L native=$TAILCAT_DIR -l static=mobe_tailcat_mobile -C link-arg=-framework -C link-arg=CoreFoundation -C link-arg=-framework -C link-arg=Foundation -C link-arg=-framework -C link-arg=Security -C link-arg=-framework -C link-arg=SystemConfiguration -C link-arg=-lresolv$ENTITLEMENTS_RUSTFLAGS" \
    "$CARGO_BIN" build --locked --release --target "$RUST_TARGET" \
    --features tauri/custom-protocol \
    --manifest-path "$ROOT/clients/native/src-tauri/Cargo.toml"

RUST_LIB="$CARGO_TARGET_DIR/$RUST_TARGET/release/libmobe_native_shell.a"
RUST_BIN="$CARGO_TARGET_DIR/$RUST_TARGET/release/mobe-desktop"
[[ -f "$RUST_LIB" ]] || fail "missing built Rust iOS static archive: $RUST_LIB"
[[ -f "$RUST_BIN" ]] || fail "missing built Rust iOS executable: $RUST_BIN"

APP_BUNDLE="$OUT/Mobe.app"
rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/assets"

cp "$RUST_BIN" "$APP_BUNDLE/Mobe"
chmod +x "$APP_BUNDLE/Mobe"
cp -R "$ROOT/gui/dist/." "$APP_BUNDLE/assets/"
printf 'APPL????' > "$APP_BUNDLE/PkgInfo"

cat > "$APP_BUNDLE/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleDisplayName</key>
    <string>mobe</string>
    <key>CFBundleExecutable</key>
    <string>Mobe</string>
    <key>CFBundleIdentifier</key>
    <string>app.mobe.mobile</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>mobe</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>$MARKETING_VERSION</string>
    <key>CFBundleSupportedPlatforms</key>
    <array>
        <string>$SUPPORTED_PLATFORM</string>
    </array>
    <key>CFBundleVersion</key>
    <string>$BUILD_NUMBER</string>
    <key>DTPlatformName</key>
    <string>$SDK_NAME</string>
    <key>LSRequiresIPhoneOS</key>
    <true/>
    <key>MinimumOSVersion</key>
    <string>$MIN_IOS_VERSION</string>
    <key>NSCameraUsageDescription</key>
    <string>mobe uses the camera only to scan the pairing QR code shown on your computer.</string>
    <key>UILaunchScreen</key>
    <dict/>
    <key>UIDeviceFamily</key>
    <array>
        <integer>1</integer>
        <integer>2</integer>
    </array>
</dict>
</plist>
EOF

write_camera_reason() {
    local strings="$APP_BUNDLE/$1.lproj/InfoPlist.strings"
    mkdir -p "${strings%/*}"
    plutil -create xml1 "$strings"
    plutil -insert NSCameraUsageDescription -string "$2" "$strings"
    plutil -convert binary1 "$strings"
}
write_camera_reason en "$(plutil -extract NSCameraUsageDescription raw -expect string -o - "$APP_BUNDLE/Info.plist")"
write_camera_reason zh-Hans "mobe 只用相机扫描电脑上显示的配对二维码。"

if [[ "$TARGET_MODE" == "app-store" ]]; then
    add_app_store_bundle_keys
fi

plutil -lint "$APP_BUNDLE/Info.plist" >/dev/null
plutil -extract UILaunchScreen raw -expect dictionary "$APP_BUNDLE/Info.plist" >/dev/null 2>&1 || \
    fail "Info.plist has no UILaunchScreen dictionary; iOS would run the app in 320x480 compatibility mode"
plutil -extract NSCameraUsageDescription raw -expect string "$APP_BUNDLE/Info.plist" >/dev/null 2>&1 || \
    fail "Info.plist has no NSCameraUsageDescription; iOS would terminate the app when pairing opens the camera"
for locale in en zh-Hans; do
    plutil -extract NSCameraUsageDescription raw -expect string "$APP_BUNDLE/$locale.lproj/InfoPlist.strings" >/dev/null 2>&1 || \
        fail "$locale.lproj/InfoPlist.strings has no NSCameraUsageDescription"
done

FILE_OUTPUT="$(file "$APP_BUNDLE/Mobe")"
[[ "$FILE_OUTPUT" == *"Mach-O 64-bit executable arm64"* ]] || \
    fail "unexpected format for Mobe executable: $FILE_OUTPUT"

OTOOL_LOG="$OUT/otool-libraries.txt"
otool -L "$APP_BUNDLE/Mobe" > "$OTOOL_LOG"

if [[ "$TARGET_MODE" == "simulator" ]]; then
    { otool -l "$APP_BUNDLE/Mobe" | grep "sectname __entitlements" >/dev/null && \
        strings -a "$APP_BUNDLE/Mobe" | grep "FAKETEAMID.app.mobe.mobile" >/dev/null; } || \
        fail "simulator executable is missing its __TEXT,__entitlements section"
fi
codesign --force --sign - --deep "$APP_BUNDLE"
CODESIGN_LOG="$OUT/codesign-verify.txt"
codesign --verify --deep --strict --verbose=2 "$APP_BUNDLE" > "$CODESIGN_LOG" 2>&1

ARCHIVE_PATH=""
APP_STORE_SDK=""
if [[ "$TARGET_MODE" == "app-store" ]]; then
    write_app_store_archive
    APP_STORE_SDK="$(run_python "$SCRIPT_DIR/ios-package/verify_sdk.py" "$ARCHIVE_PATH/Products/Applications/Mobe.app/Info.plist")"
    printf 'Verified App Store archive SDK: %s\n' "$APP_STORE_SDK"
fi

MANIFEST_PATH="$OUT/manifest.json"
run_python - "$APP_BUNDLE" "$APP_BUNDLE/Mobe" "$RUST_LIB" "$TAILCAT_LIB" "$ROOT/gui/dist/index.html" "$FILE_OUTPUT" "$OTOOL_LOG" "$CODESIGN_LOG" "$MANIFEST_PATH" "$TARGET_MODE" "$RUST_TARGET" "$SDK_NAME" "-" "$MIN_IOS_VERSION" "$MARKETING_VERSION" "$BUILD_NUMBER" "$ARCHIVE_PATH" "$APP_STORE_SDK" <<'PY'
import hashlib
import json
import os
import sys

(
    bundle_path,
    bin_path,
    rust_lib,
    tailcat_lib,
    index_html,
    file_output,
    otool_log,
    codesign_log,
    manifest_path,
    target_mode,
    rust_target,
    sdk_name,
    sign_identity,
    min_ios_version,
    marketing_version,
    build_number,
    archive_path,
    app_store_sdk,
) = sys.argv[1:]

def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

with open(otool_log, "r", encoding="utf-8") as fh:
    otool_lines = [line.strip() for line in fh if line.strip()]

with open(codesign_log, "r", encoding="utf-8") as fh:
    codesign_lines = [line.strip() for line in fh if line.strip()]

manifest = {
    "platform": "ios",
    "targetMode": target_mode,
    "rustTarget": rust_target,
    "sdkName": sdk_name,
    "minimumOsVersion": min_ios_version,
    "bundleIdentifier": "app.mobe.mobile",
    "versionName": marketing_version,
    "buildNumber": build_number,
    "archivePath": archive_path or None,
    "bundlePath": bundle_path,
    "executable": {
        "path": bin_path,
        "bytes": os.path.getsize(bin_path),
        "sha256": sha256_file(bin_path),
        "file": file_output,
    },
    "staticArchives": {
        "libmobe_native_shell.a": {
            "bytes": os.path.getsize(rust_lib),
            "sha256": sha256_file(rust_lib),
        },
        "libmobe_tailcat_mobile.a": {
            "bytes": os.path.getsize(tailcat_lib),
            "sha256": sha256_file(tailcat_lib),
        },
    },
    "frontendIndexSha256": sha256_file(index_html),
    "linkedLibraries": otool_lines[1:] if len(otool_lines) > 1 else otool_lines,
    "signing": {
        "identity": sign_identity,
        "adHoc": sign_identity == "-",
        "codesignVerified": True,
        "verifyOutput": codesign_lines,
    },
}
if app_store_sdk:
    manifest["appStoreSdk"] = json.loads(app_store_sdk)
with open(manifest_path, "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, indent=2, sort_keys=True)
    fh.write("\n")
PY

printf 'iOS app bundle ready: %s\n' "$APP_BUNDLE"
printf 'iOS manifest: %s\n' "$MANIFEST_PATH"
if [[ -n "$ARCHIVE_PATH" ]]; then
    printf 'iOS App Store archive: %s\n' "$ARCHIVE_PATH"
    printf 'iOS export options: %s\n' "$OUT/ExportOptions.plist"
fi
