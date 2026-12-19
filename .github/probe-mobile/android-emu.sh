#!/bin/bash
# Temporary probe: boot an x86_64 API 34 emulator (KVM) in the background, install
# the APK and keep the emulator running for later steps. Prints the serial.
set -euo pipefail
APK="$1"; OUT="$2"
SDK_ROOT="${ANDROID_SDK_ROOT:-${ANDROID_HOME:?}}"
IMG="system-images;android-34;google_apis;x86_64"
mkdir -p "$OUT/avd" "$OUT/android-user" "$OUT/tmp"
export ANDROID_USER_HOME="$OUT/android-user" ANDROID_AVD_HOME="$OUT/avd" TMPDIR="$OUT/tmp" ANDROID_EMU_ENABLE_CRASH_REPORTING=no
SDKM="$SDK_ROOT/cmdline-tools/latest/bin/sdkmanager"
set +o pipefail
yes | "$SDKM" --sdk_root="$SDK_ROOT" --licenses >/dev/null 2>&1
yes | "$SDKM" --sdk_root="$SDK_ROOT" platform-tools emulator "$IMG" >/dev/null
set -o pipefail
"$SDK_ROOT/cmdline-tools/latest/bin/avdmanager" create avd --force -n probe34 -k "$IMG" --device pixel_6 <<<"no" >/dev/null
nohup "$SDK_ROOT/emulator/emulator" -avd probe34 -no-window -no-audio -no-boot-anim -no-snapshot \
    -gpu swiftshader_indirect -port 5554 </dev/null >"$OUT/emulator.log" 2>&1 &
ADB="$SDK_ROOT/platform-tools/adb"
"$ADB" start-server </dev/null >/dev/null 2>&1
"$ADB" -s emulator-5554 wait-for-device </dev/null
for _ in $(seq 1 120); do
    [[ "$("$ADB" -s emulator-5554 shell getprop sys.boot_completed </dev/null 2>/dev/null | tr -d '\r\n')" == 1 ]] && break
    sleep 2
done
"$ADB" -s emulator-5554 shell input keyevent 82 </dev/null || true
"$ADB" -s emulator-5554 shell settings put global window_animation_scale 0 </dev/null || true
"$ADB" -s emulator-5554 shell settings put global transition_animation_scale 0 </dev/null || true
"$ADB" -s emulator-5554 install -r "$APK" </dev/null
echo emulator-5554 >"$OUT/serial"
