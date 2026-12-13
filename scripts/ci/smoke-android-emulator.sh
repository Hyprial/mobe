#!/bin/bash
# Android emulator launch smoke test for Mobe mobile APK.
# Decisions (2026-12-09, mobile regression guard CI, owner acceptance rule):
# - Proves the packaged Android APK installs, launches, loads the mobile Tauri
#   WebView shell (emitting readiness markers in logcat such as
#   `mobe-mobile-ipc: shellState=` or `MobeMobileShell: ipc mobile_shell_state`),
#   stays alive across the dwell window (default 8s), and emits no fatal crash
#   or ANR for app.mobe.mobile. Does not require connecting to a PC daemon.
# - Keeps AVD state isolated under MOBE_ANDROID_SMOKE_OUT and tears down the
#   emulator unconditionally on exit.
set -euo pipefail

APK_PATH="${1:-}"
OUT="${MOBE_ANDROID_SMOKE_OUT:?set MOBE_ANDROID_SMOKE_OUT to an isolated directory}"
SDK_ROOT="${ANDROID_SDK_ROOT:-${ANDROID_HOME:?set ANDROID_SDK_ROOT}}"
API_LEVEL="${MOBE_ANDROID_API:-34}"
DWELL_SECONDS="${MOBE_SMOKE_DWELL_SECONDS:-8}"
READY_TIMEOUT_SECONDS="${MOBE_SMOKE_READY_TIMEOUT:-60}"
BOOT_TIMEOUT_SECONDS="${MOBE_SMOKE_BOOT_TIMEOUT:-180}"
AVD_NAME="mobe_smoke_api${API_LEVEL}"
SYSTEM_IMAGE="system-images;android-${API_LEVEL};google_apis;x86_64"

fail() {
    printf 'smoke-android-emulator: %s\n' "$*" >&2
    exit 1
}

[[ -f "$APK_PATH" ]] || fail "APK not found: $APK_PATH"

mkdir -p "$OUT/avd" "$OUT/android-user"
export ANDROID_HOME="$SDK_ROOT"
export ANDROID_SDK_ROOT="$SDK_ROOT"
export ANDROID_USER_HOME="$OUT/android-user"
export ANDROID_AVD_HOME="$OUT/avd"

ADB_BIN="$SDK_ROOT/platform-tools/adb"
EMULATOR_BIN="$SDK_ROOT/emulator/emulator"
AVDMANAGER_BIN="$SDK_ROOT/cmdline-tools/latest/bin/avdmanager"
SDKMANAGER_BIN="$SDK_ROOT/cmdline-tools/latest/bin/sdkmanager"

for tool in "$AVDMANAGER_BIN" "$SDKMANAGER_BIN"; do
    [[ -x "$tool" ]] || fail "missing Android SDK tool: $tool"
done

missing_pkgs=()
[[ -x "$ADB_BIN" ]] || missing_pkgs+=("platform-tools")
[[ -x "$EMULATOR_BIN" ]] || missing_pkgs+=("emulator")
[[ -d "$SDK_ROOT/system-images/android-${API_LEVEL}/google_apis/x86_64" ]] || missing_pkgs+=("$SYSTEM_IMAGE")
if (( ${#missing_pkgs[@]} > 0 )); then
    set +o pipefail
    yes | "$SDKMANAGER_BIN" --sdk_root="$SDK_ROOT" --licenses >/dev/null 2>&1 || true
    yes | "$SDKMANAGER_BIN" --sdk_root="$SDK_ROOT" "${missing_pkgs[@]}" >/dev/null
    sdk_rc="${PIPESTATUS[1]}"
    set -o pipefail
    (( sdk_rc == 0 )) || fail "sdkmanager failed to install ${missing_pkgs[*]} (exit $sdk_rc)"
fi

for tool in "$ADB_BIN" "$EMULATOR_BIN"; do
    [[ -x "$tool" ]] || fail "missing Android SDK tool after sdkmanager install: $tool"
done

EMU_PID=""
cleanup() {
    set +e
    "$ADB_BIN" emu kill >/dev/null 2>&1 || true
    if [[ -n "$EMU_PID" ]]; then
        kill "$EMU_PID" >/dev/null 2>&1 || true
        wait "$EMU_PID" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

"$AVDMANAGER_BIN" create avd --force -n "$AVD_NAME" -k "$SYSTEM_IMAGE" --device pixel_6 <<< "no" >/dev/null

EMU_ARGS=(
    -avd "$AVD_NAME"
    -no-window
    -no-audio
    -no-boot-anim
    -no-snapshot
    -gpu swiftshader_indirect
)
if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
    EMU_ARGS+=(-no-accel)
fi

"$EMULATOR_BIN" "${EMU_ARGS[@]}" >"$OUT/emulator.log" 2>&1 &
EMU_PID="$!"

"$ADB_BIN" wait-for-device
boot_deadline=$((SECONDS + BOOT_TIMEOUT_SECONDS))
while true; do
    booted="$("$ADB_BIN" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r\n')"
    if [[ "$booted" == "1" ]]; then
        break
    fi
    if (( SECONDS >= boot_deadline )); then
        tail -n 40 "$OUT/emulator.log" >&2 || true
        fail "Android emulator failed to complete boot within ${BOOT_TIMEOUT_SECONDS}s"
    fi
    sleep 2
done

"$ADB_BIN" shell input keyevent 82 >/dev/null 2>&1 || true
"$ADB_BIN" logcat -c
"$ADB_BIN" install -r "$APK_PATH"
"$ADB_BIN" shell am start -W -n app.mobe.mobile/.MainActivity >"$OUT/am-start.log" 2>&1

ready_marker=""
ready_deadline=$((SECONDS + READY_TIMEOUT_SECONDS))
while true; do
    "$ADB_BIN" logcat -d >"$OUT/logcat.txt" 2>&1 || true
    if grep -Eq 'mobe-mobile-ipc: shellState=|ipc mobile_shell_state status=' "$OUT/logcat.txt"; then
        ready_marker="$(grep -Em 1 'mobe-mobile-ipc: shellState=|ipc mobile_shell_state status=' "$OUT/logcat.txt")"
        break
    fi
    if (( SECONDS >= ready_deadline )); then
        grep -E 'MobeMobileShell|mobe-mobile-ipc|app\.mobe\.mobile|AndroidRuntime|chromium|WebView' "$OUT/logcat.txt" | tail -n 60 >&2 || true
        fail "mobile shell readiness marker did not appear in logcat within ${READY_TIMEOUT_SECONDS}s"
    fi
    sleep 2
done

sleep "$DWELL_SECONDS"
"$ADB_BIN" logcat -d >"$OUT/logcat.txt" 2>&1 || true

APP_PID="$("$ADB_BIN" shell pidof app.mobe.mobile 2>/dev/null | tr -d '\r\n' || true)"
if [[ -z "$APP_PID" ]]; then
    grep -E 'MobeMobileShell|app\.mobe\.mobile|AndroidRuntime|FATAL|SIGSEGV|SIGABRT' "$OUT/logcat.txt" | tail -n 60 >&2 || true
    fail "app.mobe.mobile process exited during ${DWELL_SECONDS}s dwell window"
fi

if grep -E 'FATAL EXCEPTION|Fatal signal|ANR in app\.mobe\.mobile' "$OUT/logcat.txt" | grep -q 'app\.mobe\.mobile'; then
    grep -E 'FATAL EXCEPTION|Fatal signal|ANR in app\.mobe\.mobile' "$OUT/logcat.txt" >&2 || true
    fail "crash or ANR detected for app.mobe.mobile in logcat"
fi

printf 'Android launch smoke PASS: pid=%s dwell=%ss marker=%s\n' "$APP_PID" "$DWELL_SECONDS" "$ready_marker"
