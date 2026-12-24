#!/bin/bash
# Runs only in the disposable Mac VM or on a GitHub-hosted runner. #2283: register the service with proxy variables set, open the app without them;
# the daemon's pid and the plist bytes must not change. VOID unless the app was seen running `mobe init`. About 1 minute. Result: ~/app-open/result.txt
set -u
{ [ "${GITHUB_ACTIONS:-}" = true ] && [ "${RUNNER_ENVIRONMENT:-}" = github-hosted ]; } || { [ "$(id -un)" = admin ] && [ "$(sysctl -n kern.hv_vmm_present 2>/dev/null)" = 1 ]; } || { echo "REFUSED: not the test VM and not a GitHub-hosted runner"; exit 9; }
W=$HOME/app-open; rm -rf "${W:?}"; mkdir -p "$W"; R=$W/result.txt; say() { echo "$*" | tee -a "$R"; }
export PATH="$HOME/.local/bin:$PATH"; P=$HOME/Library/LaunchAgents/com.hyprial.mobe.daemon.plist; A=/Applications/mobe.app
unset HTTP_PROXY HTTPS_PROXY NO_PROXY http_proxy https_proxy no_proxy
dpid() { pgrep -f "mobe daemon run" | head -1; }; sum() { shasum -a 256 "$P" | cut -c1-16; }
say "macOS $(sw_vers -productVersion) cli $(mobe version | head -1 | awk '{print $2}') app $(defaults read $A/Contents/Info CFBundleShortVersionString)"
pkill -f "$A/Contents/MacOS/" ; for i in $(seq 1 40); do pgrep -f "$A/Contents/MacOS/|mobe.cli gui|mobe.gui.host" >/dev/null || break; sleep 0.5; done; sleep 2; pgrep -f "$A/Contents/MacOS/" >/dev/null && { say "BLOCKED: the old app is still open"; exit 1; }; before=$(sum)
HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9 NO_PROXY=localhost,127.0.0.1 mobe daemon service install --yes > "$W/install.out" 2>&1; say "service install exit $?"
for i in $(seq 1 30); do [ -n "$(dpid)" ] && mobe daemon status --json 2>/dev/null | tr -d ' ' | grep -q '"running":true' && break; sleep 1; done
n=$(grep -cE '<key>(HTTP|HTTPS|NO)_PROXY</key>' "$P"); p1=$(dpid); h1=$(sum); m1=$(stat -f %m "$P"); say "proxy keys in plist: $n; plist changed by install: $([ "$before" = "$h1" ] && echo no || echo yes); pid $p1"
[ "$n" = 3 ] && [ -n "$p1" ] || { say "BLOCKED: setup did not hold"; exit 1; }
say "launchd session proxy: '$(launchctl getenv HTTP_PROXY)'"
open "$A"; say "open exit $?"; s=0; bad=
for i in $(seq 1 60); do pgrep -fl "mobe(\.cli)? init" >> "$W/init-seen.txt" && s=1; q=$(dpid); [ "$q" = "$p1" ] || bad="$bad $i:${q:-none}"; sleep 0.3; done
p2=$(dpid); h2=$(sum); m2=$(stat -f %m "$P")
say "app running: $(pgrep -f "$A/Contents/MacOS/" >/dev/null && echo yes || echo no); app ran mobe init: $([ $s = 1 ] && echo yes || echo no)"
[ $s = 1 ] || { say "VOID: init was not seen, nothing is proved"; exit 1; }
[ "$p1" = "$p2" ] && [ -z "$bad" ] && [ "$h1" = "$h2" ] && [ "$m1" = "$m2" ] && say "PASS: pid $p2 and plist unchanged" || say "FAIL: pid $p1 -> $p2, plist same=$([ "$h1" = "$h2" ] && echo yes || echo no), other pids:$bad"
