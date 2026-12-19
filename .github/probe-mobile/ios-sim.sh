#!/bin/bash
# Temporary probe: boot the newest available iPhone simulator, install Mobe.app,
# start a background log stream and print the UDID.
set -euo pipefail
APP="$1"; OUT="$2"
mkdir -p "$OUT"
UDID="$(xcrun simctl list devices available -j | jq -r '[.devices | to_entries[] | select(.key|test("iOS")) | .key as $r | .value[] | select(.isAvailable and (.name|test("iPhone"))) | [$r, .name, .udid]] | sort | last | .[2]')"
[[ -n "$UDID" && "$UDID" != null ]] || { echo "no iPhone simulator" >&2; exit 1; }
xcrun simctl list devices available -j | jq -r --arg u "$UDID" '.devices | to_entries[] | .key as $r | .value[] | select(.udid==$u) | "\($r) \(.name)"' >"$OUT/simulator.txt"
defaults write com.apple.iphonesimulator ConnectHardwareKeyboard -bool false || true
xcrun simctl boot "$UDID" >/dev/null 2>&1 || true
xcrun simctl bootstatus "$UDID" -b >/dev/null
xcrun simctl install "$UDID" "$APP"
nohup xcrun simctl spawn "$UDID" log stream --style compact --level info \
    --predicate 'process == "Mobe" OR eventMessage CONTAINS "MobeMobileShell"' </dev/null >"$OUT/sim-log.txt" 2>&1 &
echo "$UDID" >"$OUT/udid"
