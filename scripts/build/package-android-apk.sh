#!/bin/bash
# Reproducible, isolated Android APK packaging pipeline for Mobe mobile shell.
# Decisions (W4c feat/mobile-packaging-verify, 2026-12-07):
# - Enforces explicit MOBE_ANDROID_OUT (rejecting $HOME and ancestors),
#   ANDROID_SDK_ROOT, ANDROID_NDK_ROOT, and JAVA_HOME without writing ~/.android,
#   ~/Library/Android, ~/.gradle, or Go telemetry under $HOME.
# - Cross-compiles Go libmobe_tailcat_mobile.so and Rust Tauri 2.12.3
#   libmobe_native_shell.so (--features tauri/custom-protocol) with
#   WRY_ANDROID_KOTLIN_FILES_OUT_DIR and TAURI_ANDROID_PROJECT_PATH so wry 0.57.2
#   and tauri 2.12.3 generate the real Kotlin host (TauriActivity, WryActivity,
#   Rust, RustWebView, Ipc), builds via isolated Gradle, signs via env-passed
#   passwords, verifies apksigner + dexdump host classes, and emits manifest.json.
# - ABI modes (2026-12-09): defaults to arm64 (arm64-v8a) and also supports
#   x86_64 so Linux CI runners with x86_64 KVM Android emulators can install
#   and launch-smoke the packaged APK natively.
# - MainActivity uses windowSoftInputMode="adjustResize" (#1354, 2026-12-20):
#   without it the soft keyboard neither resizes nor pans the window, covers the
#   lower pairing form, and the WebView's 100dvh scroll container cannot bring
#   发起配对 above the keyboard.
# - CAMERA permission (#1478, 2026-12-20): the phone scans the pairing QR code
#   with the WebView camera; wry's RustWebChromeClient asks for the CAMERA runtime
#   permission before granting VIDEO_CAPTURE, which needs it in the manifest.
#   android.hardware.camera is optional so devices without one can still install
#   and pair by hand.
# - Launcher icon (#2551, 2026-12-24): an adaptive icon (minSdk 26 covers every
#   supported version) whose foreground is icons/icon.png, the file iOS and the
#   desktop apps use, so changing that file changes every platform. The 16%
#   inset is just under the 1/6 margin outside the launcher's mask, so the
#   artwork fills the mask and its outline is cut off; the background colour is
#   the artwork's own dark green and shows only at the corners of a square mask.
#   The aligned APK is read back before any signing step, in both the --build-only
#   and the default mode, and the build fails when it names no icon.
# - versionName and versionCode (#1373 follow-up, 2026-12-20): versionName is the
#   repository VERSION file verbatim (four parts, such as 0.5.6.3; Android allows
#   any string, unlike CFBundleShortVersionString), so a packaged APK no longer
#   reports a stale hard-coded version. versionCode comes from
#   MOBE_ANDROID_VERSION_CODE (an integer from 1 to 2100000000, the Play limit;
#   default 1 for local builds); package-clients.yml passes
#   run_number * 100 + run_attempt so every later CI build has a higher code and
#   installs as an upgrade over an earlier one. Both are checked before any
#   toolchain check, written into build.gradle.kts and the raw manifest, and read
#   back from the signed APK with aapt2 dump badging. Signing keys are unchanged.
# - The Tauri app version (owner ruling 2026-12-20) also comes from VERSION:
#   no tauri*.conf.json states one, and the cargo build gets TAURI_CONFIG from
#   client_packaging_manifest.py desktop-version-config android (X.Y.Z), which
#   tauri-codegen merges into the compiled configuration.
# - Persistent signing key (owner approved 2026-12-20): CI builds and signs in two
#   invocations so the key never meets the build. --build-only runs everything
#   up to the aligned unsigned APK, records its paths in staged-apk.env under
#   MOBE_ANDROID_OUT, and refuses MOBE_ANDROID_KEYSTORE and
#   MOBE_ANDROID_STORE_PASS. --sign-staged needs MOBE_ANDROID_KEYSTORE,
#   MOBE_ANDROID_STORE_PASS, MOBE_ANDROID_KEY_ALIAS and the pinned certificate
#   MOBE_ANDROID_CERT_SHA256 (64 lowercase hex digits), skips the build, and runs
#   the sign, verify and record stages of android-package/sign.sh on the staged
#   APK; a missing value fails instead of falling back to a generated key. The
#   default mode still builds and signs in one go with a key generated under
#   MOBE_ANDROID_OUT (mobile-guard and local builds).
# - Gradle runs through android-package/gradle-retry.sh (2026-12-21): only a failed
#   dependency download is retried, never a compile or test failure.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
GRADLE_VERSION="8.9"
GRADLE_DIST_SHA256="d725d707bfabd4dfdc958c624003b3c80accc03f7037b5122c4b1d0ef15cecab"

usage() {
    cat <<'EOF'
usage:
  MOBE_ANDROID_OUT=<dir> ANDROID_SDK_ROOT=<sdk> ANDROID_NDK_ROOT=<ndk> JAVA_HOME=<jdk> \
    scripts/build/package-android-apk.sh [--build-only|--sign-staged] [arm64|x86_64]
required env: MOBE_ANDROID_OUT, ANDROID_SDK_ROOT, ANDROID_NDK_ROOT, JAVA_HOME
optional env: GO_BIN, CARGO_BIN, RUSTC_BIN, CARGO_HOME, GOMODCACHE, GRADLE_BIN,
  MOBE_ANDROID_GRADLE_DIST_ZIP, MOBE_ANDROID_API (default 34), MOBE_ANDROID_BUILD_TOOLS,
  MOBE_ANDROID_KEYSTORE (fail-closed if set and missing), MOBE_ANDROID_KEY_ALIAS,
  MOBE_ANDROID_STORE_PASS (passed via env), MOBE_SKIP_GUI_BUILD,
  MOBE_ANDROID_VERSION_CODE (integer 1..2100000000, default 1),
  MOBE_ANDROID_CERT_SHA256 (pinned signer certificate, 64 lowercase hex digits)
--build-only stops at the aligned unsigned APK and refuses any key input;
--sign-staged signs that APK and needs MOBE_ANDROID_KEYSTORE, MOBE_ANDROID_KEY_ALIAS,
MOBE_ANDROID_STORE_PASS and MOBE_ANDROID_CERT_SHA256.
versionName is read from the repository VERSION file.
EOF
}

fail() { printf 'package-android-apk: %s\n' "$*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || fail "missing required tool: $1"; }

validate_isolated_out() {
    local caller_home="${HOME:-}"
    local py_home
    py_home="$(mktemp -d)"
    local rc=0
    env HOME="$py_home" PYTHONDONTWRITEBYTECODE=1 python3 - "$1" "$caller_home" <<'PY' || rc=$?
import os, sys
out_path = os.path.realpath(os.path.abspath(sys.argv[1]))
if out_path == os.sep:
    sys.exit("MOBE_ANDROID_OUT must not be filesystem root")
if sys.argv[2]:
    home_path = os.path.realpath(os.path.abspath(sys.argv[2]))
    if out_path == home_path or home_path.startswith(out_path + os.sep):
        sys.exit(f"MOBE_ANDROID_OUT must not equal or contain HOME ({home_path}): {out_path}")
PY
    rm -rf "$py_home"
    return "$rc"
}

run_python() {
    env HOME="$ISOLATED_HOME" PYTHONDONTWRITEBYTECODE=1 python3 "$@"
}

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then usage; exit 0; fi
STAGE="all"
case "${1:-}" in
    --build-only) STAGE="build"; shift ;;
    --sign-staged) STAGE="sign"; shift ;;
esac
ABI_MODE="${1:-arm64}"
case "$ABI_MODE" in
    arm64)
        ANDROID_ABI="arm64-v8a"
        RUST_TARGET="aarch64-linux-android"
        NDK_COMPILER_PREFIX="aarch64-linux-android26"
        CC_ENV_NAME="CC_aarch64_linux_android"
        AR_ENV_NAME="AR_aarch64_linux_android"
        LINKER_ENV_NAME="CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER"
        EXPECTED_ELF="ELF 64-bit LSB shared object, ARM aarch64"
        ;;
    x86_64)
        ANDROID_ABI="x86_64"
        RUST_TARGET="x86_64-linux-android"
        NDK_COMPILER_PREFIX="x86_64-linux-android26"
        CC_ENV_NAME="CC_x86_64_linux_android"
        AR_ENV_NAME="AR_x86_64_linux_android"
        LINKER_ENV_NAME="CARGO_TARGET_X86_64_LINUX_ANDROID_LINKER"
        EXPECTED_ELF="ELF 64-bit LSB shared object, x86-64"
        ;;
    *)
        fail "unsupported target ABI mode: $ABI_MODE (expected: arm64 or x86_64)"
        ;;
esac

VERSION_NAME="$(tr -d '[:space:]' < "$ROOT/VERSION")"
[[ "$VERSION_NAME" =~ ^(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2,3}$ ]] || \
    fail "VERSION must be three or four dot-separated integers, got: '$VERSION_NAME'"
VERSION_CODE="${MOBE_ANDROID_VERSION_CODE:-1}"
[[ "$VERSION_CODE" =~ ^[1-9][0-9]{0,9}$ ]] && (( VERSION_CODE <= 2100000000 )) || \
    fail "MOBE_ANDROID_VERSION_CODE must be an integer from 1 to 2100000000, got: '$VERSION_CODE'"

EXPECTED_CERT_SHA256="${MOBE_ANDROID_CERT_SHA256:-}"
[[ -z "$EXPECTED_CERT_SHA256" || "$EXPECTED_CERT_SHA256" =~ ^[0-9a-f]{64}$ ]] || \
    fail "MOBE_ANDROID_CERT_SHA256 must be 64 lowercase hex digits"
if [[ "$STAGE" == "build" ]]; then
    [[ -z "${MOBE_ANDROID_KEYSTORE:-}" && -z "${MOBE_ANDROID_STORE_PASS:-}" ]] || \
        fail "--build-only refuses MOBE_ANDROID_KEYSTORE and MOBE_ANDROID_STORE_PASS; the key belongs to --sign-staged only"
elif [[ "$STAGE" == "sign" ]]; then
    for name in MOBE_ANDROID_KEYSTORE MOBE_ANDROID_STORE_PASS MOBE_ANDROID_KEY_ALIAS MOBE_ANDROID_CERT_SHA256; do
        [[ -n "${!name:-}" ]] || fail "--sign-staged needs $name"
    done
fi

OUT="${MOBE_ANDROID_OUT:-}"
[[ -n "$OUT" ]] || fail "MOBE_ANDROID_OUT is required and must point to an isolated directory"
SDK_ROOT="${ANDROID_SDK_ROOT:-}"
[[ -n "$SDK_ROOT" ]] || fail "ANDROID_SDK_ROOT is required"
NDK_ROOT="${ANDROID_NDK_ROOT:-}"
[[ -n "$NDK_ROOT" ]] || fail "ANDROID_NDK_ROOT is required"
JDK_HOME="${JAVA_HOME:-}"
[[ -n "$JDK_HOME" ]] || fail "JAVA_HOME is required"

need python3
validate_isolated_out "$OUT" || fail "unsafe MOBE_ANDROID_OUT: $OUT"
[[ -d "$SDK_ROOT" ]] || fail "ANDROID_SDK_ROOT does not exist: $SDK_ROOT"
[[ -d "$NDK_ROOT" ]] || fail "ANDROID_NDK_ROOT does not exist: $NDK_ROOT"
[[ -d "$JDK_HOME" ]] || fail "JAVA_HOME does not exist: $JDK_HOME"

EXPLICIT_KEYSTORE="${MOBE_ANDROID_KEYSTORE:-}"
[[ -z "$EXPLICIT_KEYSTORE" || -f "$EXPLICIT_KEYSTORE" ]] || \
    fail "explicit MOBE_ANDROID_KEYSTORE does not exist: $EXPLICIT_KEYSTORE"

GO_BIN="${GO_BIN:-go}"
CARGO_BIN="${CARGO_BIN:-cargo}"
RUSTC_BIN="${RUSTC_BIN:-rustc}"
API_LEVEL="${MOBE_ANDROID_API:-34}"
KEY_ALIAS="${MOBE_ANDROID_KEY_ALIAS:-mobe-mobile}"
STORE_PASS="${MOBE_ANDROID_STORE_PASS:-mobe-mobile-local}"

mkdir -p "$OUT"
OUT="$(cd -- "$OUT" && pwd)"

export ANDROID_HOME="$SDK_ROOT" ANDROID_SDK_ROOT="$SDK_ROOT" ANDROID_NDK_ROOT="$NDK_ROOT"
export ANDROID_USER_HOME="$OUT/android-user" ANDROID_AVD_HOME="$OUT/avd" GRADLE_USER_HOME="$OUT/gradle"
unset ANDROID_SDK_HOME
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$OUT/cargo-target}" GOCACHE="${GOCACHE:-$OUT/go-cache}"
export GOMODCACHE="${GOMODCACHE:-$OUT/go-mod}" GOENV="$OUT/go-env" GOTELEMETRY="off"
export GOTELEMETRYDIR="$OUT/go-telemetry" XDG_CACHE_HOME="$OUT/xdg-cache" XDG_CONFIG_HOME="$OUT/xdg-config"
export npm_config_cache="$OUT/npm-cache" TMPDIR="$OUT/tmp"
ISOLATED_HOME="$OUT/home"
ISOLATED_JVM_HOME="$OUT/jvm-home"
mkdir -p "$ANDROID_USER_HOME" "$ANDROID_AVD_HOME" "$GRADLE_USER_HOME" "$CARGO_TARGET_DIR" \
    "$GOCACHE" "$GOMODCACHE" "$GOTELEMETRYDIR" "$XDG_CACHE_HOME" "$XDG_CONFIG_HOME" \
    "$npm_config_cache" "$ISOLATED_HOME" "$ISOLATED_JVM_HOME" "$TMPDIR"
export GRADLE_OPTS="-Duser.home=$ISOLATED_JVM_HOME -DANDROID_USER_HOME=$ANDROID_USER_HOME"
export JAVA_TOOL_OPTIONS="-Duser.home=$ISOLATED_JVM_HOME"

JAVAC_BIN="$JDK_HOME/bin/javac"
KEYTOOL_BIN="$JDK_HOME/bin/keytool"
[[ -x "$JAVAC_BIN" ]] || fail "javac not found under JAVA_HOME: $JAVAC_BIN"
[[ -x "$KEYTOOL_BIN" ]] || fail "keytool not found under JAVA_HOME: $KEYTOOL_BIN"
ANDROID_JAR="$SDK_ROOT/platforms/android-$API_LEVEL/android.jar"
[[ -f "$ANDROID_JAR" ]] || fail "missing Android platform jar: $ANDROID_JAR"

resolve_build_tools() {
    if [[ -n "${MOBE_ANDROID_BUILD_TOOLS:-}" ]]; then
        printf '%s\n' "$SDK_ROOT/build-tools/$MOBE_ANDROID_BUILD_TOOLS"
        return 0
    fi
    local latest
    latest="$(for e in "$SDK_ROOT/build-tools"/*; do [[ -d "$e" ]] && basename "$e"; done | sort -V | tail -n 1)"
    [[ -n "$latest" ]] || fail "no build-tools version found under $SDK_ROOT/build-tools"
    printf '%s\n' "$SDK_ROOT/build-tools/$latest"
}

ndk_host() {
    for h in darwin-x86_64 darwin-arm64 linux-x86_64; do
        if [[ -d "$NDK_ROOT/toolchains/llvm/prebuilt/$h" ]]; then printf '%s\n' "$h"; return 0; fi
    done
    fail "unsupported Android NDK host prebuilt directory under $NDK_ROOT"
}

resolve_gradle() {
    if [[ -n "${GRADLE_BIN:-}" ]]; then
        [[ -x "$GRADLE_BIN" ]] || fail "configured GRADLE_BIN is not executable: $GRADLE_BIN"
        printf '%s\n' "$GRADLE_BIN"
        return 0
    fi
    if command -v gradle >/dev/null 2>&1; then command -v gradle; return 0; fi
    local dist_root="$GRADLE_USER_HOME/dist"
    local installed="$dist_root/gradle-$GRADLE_VERSION/bin/gradle"
    if [[ -x "$installed" ]]; then printf '%s\n' "$installed"; return 0; fi
    mkdir -p "$dist_root"
    local zip_path="${MOBE_ANDROID_GRADLE_DIST_ZIP:-$dist_root/gradle-$GRADLE_VERSION-bin.zip}"
    if [[ ! -f "$zip_path" ]]; then
        need curl
        curl -fsSL "https://services.gradle.org/distributions/gradle-$GRADLE_VERSION-bin.zip" -o "$zip_path.tmp"
        mv "$zip_path.tmp" "$zip_path"
    fi
    local actual_sha
    actual_sha="$(shasum -a 256 "$zip_path" | awk '{print $1}')"
    [[ "$actual_sha" == "$GRADLE_DIST_SHA256" ]] || fail "gradle sha256 mismatch: $actual_sha"
    unzip -q -o "$zip_path" -d "$dist_root"
    [[ -x "$installed" ]] || fail "gradle binary missing after unpack: $installed"
    printf '%s\n' "$installed"
}

BUILD_TOOLS_DIR="$(resolve_build_tools)"
ZIPALIGN_BIN="$BUILD_TOOLS_DIR/zipalign"
APKSIGNER_BIN="$BUILD_TOOLS_DIR/apksigner"
DEXDUMP_BIN="$BUILD_TOOLS_DIR/dexdump"
AAPT2_BIN="$BUILD_TOOLS_DIR/aapt2"
for tool in "$ZIPALIGN_BIN" "$APKSIGNER_BIN" "$DEXDUMP_BIN" "$AAPT2_BIN"; do
    [[ -x "$tool" ]] || fail "missing Android build tool: $tool"
done

source "$SCRIPT_DIR/android-package/sign.sh"
STAGED_ENV="$OUT/staged-apk.env"
FRONTEND_INDEX="$ROOT/gui/dist/index.html"
if [[ "$STAGE" == "sign" ]]; then
    [[ -f "$STAGED_ENV" ]] || fail "--sign-staged needs a --build-only run in MOBE_ANDROID_OUT: missing $STAGED_ENV"
    source "$STAGED_ENV"
    [[ "$STAGED_ABI" == "$ANDROID_ABI" ]] || fail "staged APK is for $STAGED_ABI, not $ANDROID_ABI"
    API_LEVEL="$STAGED_API_LEVEL" VERSION_NAME="$STAGED_VERSION_NAME" VERSION_CODE="$STAGED_VERSION_CODE"
    ALIGNED_APK="$STAGED_ALIGNED_APK" SHELL_SO_STAGED="$STAGED_SHELL_SO" TAILCAT_SO="$STAGED_TAILCAT_SO"
    FRONTEND_INDEX="$STAGED_FRONTEND_INDEX"
    for staged in "$ALIGNED_APK" "$SHELL_SO_STAGED" "$TAILCAT_SO" "$FRONTEND_INDEX"; do
        [[ -f "$staged" ]] || fail "staged file is missing: $staged"
    done
    SIGNED_APK="$OUT/mobe-mobile-$ANDROID_ABI.apk"
    KEYSTORE_PATH="$EXPLICIT_KEYSTORE"
    SIGNING_METHOD="persistent-keystore"
    sign_verify_and_record
    exit 0
fi

NDK_BIN="$NDK_ROOT/toolchains/llvm/prebuilt/$(ndk_host)/bin"
NDK_CLANG="$NDK_BIN/${NDK_COMPILER_PREFIX}-clang"
NDK_AR="$NDK_BIN/llvm-ar"
NDK_STRIP="$NDK_BIN/llvm-strip"
NDK_READOBJ="$NDK_BIN/llvm-readobj"
[[ -x "$NDK_CLANG" ]] || fail "missing NDK clang: $NDK_CLANG"
[[ -x "$NDK_AR" ]] || fail "missing NDK ar: $NDK_AR"
[[ -x "$NDK_STRIP" ]] || fail "missing NDK llvm-strip: $NDK_STRIP"
[[ -x "$NDK_READOBJ" ]] || fail "missing NDK llvm-readobj: $NDK_READOBJ"

for req in "$GO_BIN" "$CARGO_BIN" "$RUSTC_BIN" shasum file unzip; do need "$req"; done

if [[ "${MOBE_SKIP_GUI_BUILD:-0}" != "1" ]]; then
    need npm
    npm --prefix "$ROOT/gui" run build
    npm --prefix "$ROOT/gui" run verify:production-copy
fi
[[ -f "$FRONTEND_INDEX" ]] || fail "missing built frontend asset: $FRONTEND_INDEX"

TAILCAT_OUT="$OUT/tailcat"
env HOME="$ISOLATED_JVM_HOME" MOBE_MOBILE_OUT="$TAILCAT_OUT" GO_BIN="$GO_BIN" CARGO_BIN="$CARGO_BIN" \
    RUSTC_BIN="$RUSTC_BIN" ANDROID_NDK_ROOT="$NDK_ROOT" GOCACHE="$GOCACHE" GOMODCACHE="$GOMODCACHE" \
    GOENV="$GOENV" GOTELEMETRY="off" GOTELEMETRYDIR="$GOTELEMETRYDIR" XDG_CACHE_HOME="$XDG_CACHE_HOME" \
    XDG_CONFIG_HOME="$XDG_CONFIG_HOME" "$SCRIPT_DIR/build-tailcat-mobile.sh" android

TAILCAT_SO="$TAILCAT_OUT/stripped/android-$ANDROID_ABI/libmobe_tailcat_mobile.so"
[[ -f "$TAILCAT_SO" ]] || fail "missing built tailcat library: $TAILCAT_SO"

ANDROID_APP_DIR="$OUT/android-app"
KOTLIN_OUT_DIR="$ANDROID_APP_DIR/app/src/main/java/app/mobe/mobile"
rm -rf "$ANDROID_APP_DIR"
mkdir -p "$KOTLIN_OUT_DIR" "$ANDROID_APP_DIR/app/src/main/assets" "$ANDROID_APP_DIR/app/src/main/jniLibs/$ANDROID_ABI"

TAURI_VERSION_CONFIG="$(run_python "$ROOT/scripts/build/client_packaging_manifest.py" desktop-version-config android "$ROOT/VERSION")"
env TAURI_CONFIG="$TAURI_VERSION_CONFIG" "${CC_ENV_NAME}=$NDK_CLANG" "${AR_ENV_NAME}=$NDK_AR" \
    "${LINKER_ENV_NAME}=$NDK_CLANG" CARGO_TARGET_DIR="$CARGO_TARGET_DIR" \
    RUSTC="$RUSTC_BIN" WRY_ANDROID_KOTLIN_FILES_OUT_DIR="$KOTLIN_OUT_DIR" \
    WRY_ANDROID_PACKAGE="app.mobe.mobile" WRY_ANDROID_LIBRARY="mobe_native_shell" \
    TAURI_ANDROID_PROJECT_PATH="$ANDROID_APP_DIR" TAURI_ANDROID_PACKAGE_UNESCAPED="app.mobe.mobile" \
    RUSTFLAGS="-L native=$TAILCAT_OUT/stripped/android-$ANDROID_ABI -l dylib=mobe_tailcat_mobile" \
    "$CARGO_BIN" build --locked --release --lib --target "$RUST_TARGET" \
    --features tauri/custom-protocol --manifest-path "$ROOT/clients/native/src-tauri/Cargo.toml"

RUST_SO_RAW="$CARGO_TARGET_DIR/$RUST_TARGET/release/libmobe_native_shell.so"
[[ -f "$RUST_SO_RAW" ]] || fail "missing built Rust mobile shell library: $RUST_SO_RAW"

for gen in TauriActivity.kt WryActivity.kt Rust.kt RustWebView.kt RustWebViewClient.kt RustWebChromeClient.kt Ipc.kt Logger.kt PermissionHelper.kt; do
    [[ -f "$KOTLIN_OUT_DIR/$gen" ]] || fail "missing generated Tauri/Wry Kotlin host file: $KOTLIN_OUT_DIR/$gen"
done
[[ -f "$KOTLIN_OUT_DIR/proguard-wry.pro" ]] && mv "$KOTLIN_OUT_DIR/proguard-wry.pro" "$ANDROID_APP_DIR/app/proguard-wry.pro"

TAURI_ANDROID_SRC="$(run_python - "$ANDROID_APP_DIR/tauri.settings.gradle" <<'PY'
import re, sys
m = re.search(r"project\(':tauri-android'\)\.projectDir\s*=\s*new File\(\"([^\"]+)\"\)", open(sys.argv[1], encoding="utf-8").read())
if not m:
    sys.exit("unable to locate :tauri-android projectDir in tauri.settings.gradle")
print(m.group(1))
PY
)"
[[ -d "$TAURI_ANDROID_SRC/src/main" ]] || fail "missing tauri-android library sources under: $TAURI_ANDROID_SRC"

mkdir -p "$ANDROID_APP_DIR/tauri-android/src"
cp -R "$TAURI_ANDROID_SRC/src/main" "$ANDROID_APP_DIR/tauri-android/src/main"
[[ -f "$TAURI_ANDROID_SRC/consumer-rules.pro" ]] && cp "$TAURI_ANDROID_SRC/consumer-rules.pro" "$ANDROID_APP_DIR/tauri-android/consumer-rules.pro"

cp "$TAILCAT_SO" "$ANDROID_APP_DIR/app/src/main/jniLibs/$ANDROID_ABI/libmobe_tailcat_mobile.so"
SHELL_SO_STAGED="$ANDROID_APP_DIR/app/src/main/jniLibs/$ANDROID_ABI/libmobe_native_shell.so"
cp "$RUST_SO_RAW" "$SHELL_SO_STAGED"
"$NDK_STRIP" --strip-unneeded "$SHELL_SO_STAGED"

SHELL_FILE_DESC="$(file "$SHELL_SO_STAGED")"
[[ "$SHELL_FILE_DESC" == *"$EXPECTED_ELF"* ]] || fail "unexpected format: $SHELL_FILE_DESC"
[[ "$("$NDK_READOBJ" --needed-libs "$SHELL_SO_STAGED")" == *"libmobe_tailcat_mobile.so"* ]] || \
    fail "libmobe_native_shell.so does not declare DT_NEEDED on libmobe_tailcat_mobile.so"

cp -R "$ROOT/gui/dist/." "$ANDROID_APP_DIR/app/src/main/assets/"

cat > "$KOTLIN_OUT_DIR/MainActivity.kt" <<'EOF'
package app.mobe.mobile
class MainActivity : TauriActivity() {
  companion object { init { System.loadLibrary("mobe_tailcat_mobile") } }
}
EOF

cat > "$ANDROID_APP_DIR/app/src/main/AndroidManifest.xml" <<EOF
<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
  <uses-permission android:name="android.permission.INTERNET" />
  <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />
  <uses-permission android:name="android.permission.CAMERA" />
  <uses-feature android:name="android.hardware.camera" android:required="false" />
  <application android:label="mobe" android:icon="@mipmap/ic_launcher" android:theme="@style/Theme.AppCompat.DayNight.NoActionBar" android:allowBackup="false" android:usesCleartextTraffic="false" android:extractNativeLibs="true">
    <activity android:name=".MainActivity" android:exported="true" android:launchMode="singleTask" android:windowSoftInputMode="adjustResize" android:configChanges="orientation|keyboardHidden|keyboard|screenSize|locale|smallestScreenSize|screenLayout|uiMode">
      <intent-filter>
        <action android:name="android.intent.action.MAIN" />
        <category android:name="android.intent.category.LAUNCHER" />
      </intent-filter>
    </activity>
  </application>
</manifest>
EOF

ANDROID_RES_DIR="$ANDROID_APP_DIR/app/src/main/res"
mkdir -p "$ANDROID_RES_DIR/drawable-nodpi" "$ANDROID_RES_DIR/mipmap-anydpi-v26" "$ANDROID_RES_DIR/values"
cp "$ROOT/clients/native/src-tauri/icons/icon.png" "$ANDROID_RES_DIR/drawable-nodpi/ic_launcher_art.png"
cat > "$ANDROID_RES_DIR/values/ic_launcher.xml" <<'EOF'
<?xml version="1.0" encoding="utf-8"?>
<resources>
  <color name="ic_launcher_background">#182A20</color>
</resources>
EOF
cat > "$ANDROID_RES_DIR/mipmap-anydpi-v26/ic_launcher.xml" <<'EOF'
<?xml version="1.0" encoding="utf-8"?>
<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">
  <background android:drawable="@color/ic_launcher_background" />
  <foreground>
    <inset android:drawable="@drawable/ic_launcher_art" android:inset="16%" />
  </foreground>
</adaptive-icon>
EOF

cat > "$ANDROID_APP_DIR/settings.gradle.kts" <<'EOF'
pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }
dependencyResolutionManagement {
  repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
  repositories { google(); mavenCentral() }
}
rootProject.name = "mobe-mobile"
include(":app")
include(":tauri-android")
EOF

cat > "$ANDROID_APP_DIR/build.gradle.kts" <<'EOF'
plugins {
  id("com.android.application") version "8.5.2" apply false
  id("com.android.library") version "8.5.2" apply false
  id("org.jetbrains.kotlin.android") version "2.0.21" apply false
}
EOF

cat > "$ANDROID_APP_DIR/gradle.properties" <<EOF
android.useAndroidX=true
android.nonTransitiveRClass=true
org.gradle.jvmargs=-Xmx2048m -Dfile.encoding=UTF-8 -Duser.home=$ISOLATED_JVM_HOME -DANDROID_USER_HOME=$ANDROID_USER_HOME
org.gradle.daemon=false
EOF
printf 'sdk.dir=%s\n' "$SDK_ROOT" > "$ANDROID_APP_DIR/local.properties"

cat > "$ANDROID_APP_DIR/tauri-android/build.gradle.kts" <<EOF
import org.jetbrains.kotlin.gradle.dsl.JvmTarget
plugins { id("com.android.library"); id("org.jetbrains.kotlin.android") }
android {
  namespace = "app.tauri"; compileSdk = $API_LEVEL
  defaultConfig { minSdk = 26; consumerProguardFiles("consumer-rules.pro") }
  compileOptions { sourceCompatibility = JavaVersion.VERSION_1_8; targetCompatibility = JavaVersion.VERSION_1_8 }
  buildFeatures { buildConfig = true }
}
kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_1_8) } }
dependencies {
  implementation("androidx.core:core-ktx:1.13.1")
  implementation("androidx.appcompat:appcompat:1.7.0")
  implementation("com.google.android.material:material:1.12.0")
  implementation("com.fasterxml.jackson.core:jackson-databind:2.15.3")
  implementation("com.fasterxml.jackson.datatype:jackson-datatype-json-org:2.15.3") { exclude(group = "org.json", module = "json") }
}
EOF

cat > "$ANDROID_APP_DIR/app/build.gradle.kts" <<EOF
import org.jetbrains.kotlin.gradle.dsl.JvmTarget
plugins { id("com.android.application"); id("org.jetbrains.kotlin.android") }
android {
  namespace = "app.mobe.mobile"; compileSdk = $API_LEVEL
  defaultConfig {
    applicationId = "app.mobe.mobile"; minSdk = 26; targetSdk = $API_LEVEL
    versionCode = $VERSION_CODE; versionName = "$VERSION_NAME"
    ndk { abiFilters += listOf("$ANDROID_ABI") }
  }
  buildTypes { getByName("release") { isMinifyEnabled = false } }
  compileOptions { sourceCompatibility = JavaVersion.VERSION_1_8; targetCompatibility = JavaVersion.VERSION_1_8 }
  buildFeatures { buildConfig = true }
  packaging { jniLibs { useLegacyPackaging = true } }
}
kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_1_8) } }
dependencies {
  implementation(project(":tauri-android"))
  implementation("androidx.core:core-ktx:1.13.1")
  implementation("androidx.appcompat:appcompat:1.7.0")
  implementation("androidx.webkit:webkit:1.11.0")
  implementation("androidx.lifecycle:lifecycle-process:2.8.7")
  implementation("com.google.android.material:material:1.12.0")
}
EOF

GRADLE_EXEC="$(resolve_gradle)"
GRADLE_PROXY_ARGS=()
while IFS= read -r proxy_arg; do
    [[ -n "$proxy_arg" ]] && GRADLE_PROXY_ARGS+=("$proxy_arg")
done < <(run_python - "${HTTP_PROXY:-${http_proxy:-}}" "${HTTPS_PROXY:-${https_proxy:-}}" <<'PY'
import sys
from urllib.parse import urlparse
for scheme, raw in (("http", sys.argv[1]), ("https", sys.argv[2])):
    if not raw:
        continue
    p = urlparse(raw if "://" in raw else f"http://{raw}")
    if p.hostname and p.port:
        print(f"-D{scheme}.proxyHost={p.hostname}\n-D{scheme}.proxyPort={p.port}")
PY
)

if (( ${#GRADLE_PROXY_ARGS[@]} > 0 )); then
    env HOME="$ISOLATED_JVM_HOME" /bin/bash "$SCRIPT_DIR/android-package/gradle-retry.sh" "$OUT/gradle-build.log" "$GRADLE_EXEC" --no-daemon "${GRADLE_PROXY_ARGS[@]}" -p "$ANDROID_APP_DIR" :app:assembleRelease
else
    env HOME="$ISOLATED_JVM_HOME" /bin/bash "$SCRIPT_DIR/android-package/gradle-retry.sh" "$OUT/gradle-build.log" "$GRADLE_EXEC" --no-daemon -p "$ANDROID_APP_DIR" :app:assembleRelease
fi

UNSIGNED_APK="$ANDROID_APP_DIR/app/build/outputs/apk/release/app-release-unsigned.apk"
[[ -f "$UNSIGNED_APK" ]] || fail "missing Gradle unsigned APK output: $UNSIGNED_APK"
ALIGNED_APK="$OUT/mobe-mobile-$ANDROID_ABI-aligned.apk"
SIGNED_APK="$OUT/mobe-mobile-$ANDROID_ABI.apk"
"$ZIPALIGN_BIN" -f -p 4 "$UNSIGNED_APK" "$ALIGNED_APK"
ICON_LOG="$OUT/aapt2-icon.txt"
"$AAPT2_BIN" dump badging "$ALIGNED_APK" > "$ICON_LOG"
grep -Eq "^application: label='mobe' icon='[^']+'" "$ICON_LOG" || \
    fail "APK has no launcher icon or a different name: $(grep '^application: ' "$ICON_LOG" || true)"

if [[ "$STAGE" == "build" ]]; then
    {
        printf 'STAGED_ABI=%q\n' "$ANDROID_ABI"
        printf 'STAGED_API_LEVEL=%q\n' "$API_LEVEL"
        printf 'STAGED_VERSION_NAME=%q\n' "$VERSION_NAME"
        printf 'STAGED_VERSION_CODE=%q\n' "$VERSION_CODE"
        printf 'STAGED_ALIGNED_APK=%q\n' "$ALIGNED_APK"
        printf 'STAGED_SHELL_SO=%q\n' "$SHELL_SO_STAGED"
        printf 'STAGED_TAILCAT_SO=%q\n' "$TAILCAT_SO"
        printf 'STAGED_FRONTEND_INDEX=%q\n' "$FRONTEND_INDEX"
    } > "$STAGED_ENV"
    printf 'Android aligned unsigned APK staged: %s\n' "$ALIGNED_APK"
    exit 0
fi

if [[ -n "$EXPLICIT_KEYSTORE" ]]; then
    KEYSTORE_PATH="$EXPLICIT_KEYSTORE"
    SIGNING_METHOD="explicit-keystore"
else
    KEYSTORE_PATH="$OUT/keystore/mobe-mobile-local.p12"
    SIGNING_METHOD="local-ephemeral-keystore"
    if [[ ! -f "$KEYSTORE_PATH" ]]; then
        mkdir -p "$(dirname "$KEYSTORE_PATH")"
        env MOBE_KEYSTORE_PASSWORD="$STORE_PASS" "$KEYTOOL_BIN" -genkeypair -noprompt \
            -keystore "$KEYSTORE_PATH" -storetype PKCS12 -storepass:env MOBE_KEYSTORE_PASSWORD \
            -alias "$KEY_ALIAS" -keyalg RSA -keysize 2048 -validity 3650 -dname "CN=Mobe Mobile Local,O=Mobe,C=US"
    fi
fi
[[ -z "$EXPECTED_CERT_SHA256" || -n "$EXPLICIT_KEYSTORE" ]] || \
    fail "MOBE_ANDROID_CERT_SHA256 pins a key, so it needs MOBE_ANDROID_KEYSTORE"
sign_verify_and_record
