#!/bin/bash
# iOS Simulator launch smoke test for Mobe.app.
# Decisions (2026-12-09, mobile regression guard CI, owner acceptance rule):
# - Boots an available iPhone simulator via xcrun simctl, installs the ad-hoc
#   signed simulator Mobe.app bundle, launches app.mobe.mobile with captured
#   stdout/stderr and unified simulator logs, asserts the process stays alive
#   across the dwell window (default 8s), checks for mobile shell readiness
#   markers, and verifies zero crash reports. Does not require a PC daemon.
# - Runtime identifiers may append a model qualifier after the numeric version;
#   only the version prefix participates in SDK matching and version ordering.
set -euo pipefail

APP_BUNDLE="${1:-}"
OUT="${MOBE_IOS_SMOKE_OUT:?set MOBE_IOS_SMOKE_OUT to an isolated directory}"
DWELL_SECONDS="${MOBE_SMOKE_DWELL_SECONDS:-8}"
READY_TIMEOUT_SECONDS="${MOBE_SMOKE_READY_TIMEOUT:-30}"
BUNDLE_ID="app.mobe.mobile"

fail() {
    printf 'smoke-ios-simulator: %s\n' "$*" >&2
    exit 1
}

[[ -d "$APP_BUNDLE" ]] || fail "iOS app bundle not found: $APP_BUNDLE"
mkdir -p "$OUT"

SIM_UDID="$(uv run --no-project --python 3.12 python - <<'PY'
import json
import re
import subprocess
import sys

sdk = subprocess.check_output(["xcrun", "--sdk", "iphonesimulator", "--show-sdk-version"], text=True).strip()
sdk_series = tuple(map(int, sdk.split(".")[:2]))
raw = subprocess.check_output(["xcrun", "simctl", "list", "devices", "available", "-j"], text=True)
candidates = []
ios_runtime = re.compile(r"com\.apple\.CoreSimulator\.SimRuntime\.iOS-([0-9]+)-([0-9]+)(?:-([0-9]+))?(?=-[^0-9-]|$)")
for runtime, devices in json.loads(raw).get("devices", {}).items():
    match = ios_runtime.match(runtime)
    if not match:
        continue
    version = tuple(int(part) for part in match.groups() if part is not None)
    if version[:2] != sdk_series:
        continue
    for dev in devices:
        name = dev.get("name", "")
        if dev.get("isAvailable") and name.startswith("iPhone ") and name != "iPhone Duo":
            candidates.append((version, name, dev["udid"]))
if not candidates:
    sys.exit(f"no available single-device iPhone simulator found for iOS SDK {sdk}")
version, name, udid = max(candidates)
print(f"Simulator: {name} on iOS {'.'.join(map(str, version))} (SDK {sdk})", file=sys.stderr)
print(udid)
PY
)"
[[ -n "$SIM_UDID" ]] || fail "unable to resolve an available iPhone simulator UDID"

LOG_PID=""
cleanup() {
    set +e
    if [[ -n "$LOG_PID" ]]; then
        kill "$LOG_PID" >/dev/null 2>&1 || true
        wait "$LOG_PID" >/dev/null 2>&1 || true
    fi
    xcrun simctl terminate "$SIM_UDID" "$BUNDLE_ID" >/dev/null 2>&1 || true
    xcrun simctl shutdown "$SIM_UDID" >/dev/null 2>&1 || true
}
trap cleanup EXIT

xcrun simctl boot "$SIM_UDID" >/dev/null 2>&1 || true
xcrun simctl bootstatus "$SIM_UDID" -b
xcrun simctl install "$SIM_UDID" "$APP_BUNDLE"

CRASH_DIR="$HOME/Library/Logs/DiagnosticReports"
BEFORE_CRASHES="$OUT/crashes-before.txt"
AFTER_CRASHES="$OUT/crashes-after.txt"
if [[ -d "$CRASH_DIR" ]]; then
    ls -1 "$CRASH_DIR" | sort >"$BEFORE_CRASHES"
else
    : >"$BEFORE_CRASHES"
fi

: >"$OUT/app-stdout.log"
: >"$OUT/app-stderr.log"
: >"$OUT/sim-log.txt"

xcrun simctl spawn "$SIM_UDID" log stream --style compact --level info \
    --predicate 'process == "Mobe" OR eventMessage CONTAINS "mobe-mobile-ipc" OR eventMessage CONTAINS "MobeMobileShell"' \
    >"$OUT/sim-log.txt" 2>&1 &
LOG_PID="$!"
sleep 1

LAUNCH_OUT="$(xcrun simctl launch --stdout="$OUT/app-stdout.log" --stderr="$OUT/app-stderr.log" "$SIM_UDID" "$BUNDLE_ID")"
printf '%s\n' "$LAUNCH_OUT" >"$OUT/launch.txt"
APP_PID="$(printf '%s\n' "$LAUNCH_OUT" | awk '{print $2}' | tr -d '\r\n')"
[[ "$APP_PID" =~ ^[0-9]+$ ]] || fail "unexpected simctl launch output: $LAUNCH_OUT"

ready_marker=""
ready_deadline=$((SECONDS + READY_TIMEOUT_SECONDS))
while true; do
    if ! kill -0 "$APP_PID" 2>/dev/null; then
        cat "$OUT/app-stdout.log" "$OUT/app-stderr.log" "$OUT/sim-log.txt" >&2 || true
        fail "Mobe (pid=$APP_PID) exited before mobile shell readiness marker appeared"
    fi
    if grep -Eq 'mobe-mobile-ipc: shellState=|ipc mobile_shell_state status=' "$OUT/app-stdout.log" "$OUT/app-stderr.log" "$OUT/sim-log.txt" 2>/dev/null; then
        ready_marker="$(grep -hEm 1 'mobe-mobile-ipc: shellState=|ipc mobile_shell_state status=' "$OUT/app-stdout.log" "$OUT/app-stderr.log" "$OUT/sim-log.txt")"
        break
    fi
    if (( SECONDS >= ready_deadline )); then
        tail -n 60 "$OUT/app-stdout.log" "$OUT/app-stderr.log" "$OUT/sim-log.txt" >&2 || true
        fail "mobile shell readiness marker did not appear within ${READY_TIMEOUT_SECONDS}s"
    fi
    sleep 1
done

sleep "$DWELL_SECONDS"
if ! kill -0 "$APP_PID" 2>/dev/null; then
    tail -n 60 "$OUT/app-stdout.log" "$OUT/app-stderr.log" "$OUT/sim-log.txt" >&2 || true
    fail "Mobe (pid=$APP_PID) exited during ${DWELL_SECONDS}s dwell window"
fi

if [[ -d "$CRASH_DIR" ]]; then
    ls -1 "$CRASH_DIR" | sort >"$AFTER_CRASHES"
else
    : >"$AFTER_CRASHES"
fi
NEW_CRASHES="$(comm -13 "$BEFORE_CRASHES" "$AFTER_CRASHES" | grep -i '^Mobe' || true)"
if [[ -n "$NEW_CRASHES" ]]; then
    fail "new Mobe crash report(s) detected: $NEW_CRASHES"
fi

printf 'iOS launch smoke PASS: udid=%s pid=%s dwell=%ss marker=%s\n' "$SIM_UDID" "$APP_PID" "$DWELL_SECONDS" "$ready_marker"
