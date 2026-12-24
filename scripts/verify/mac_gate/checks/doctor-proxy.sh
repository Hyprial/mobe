#!/bin/bash
# Runs only in the disposable Mac VM or on a GitHub-hosted runner. #2595: service installed with proxy variables; what do `doctor` and `doctor --fix` do in a
# terminal without them? Control: doctor with the same variables must not complain. About 1 minute. Result: ~/doctor-proxy/result.txt
set -u
{ [ "${GITHUB_ACTIONS:-}" = true ] && [ "${RUNNER_ENVIRONMENT:-}" = github-hosted ]; } || { [ "$(id -un)" = admin ] && [ "$(sysctl -n kern.hv_vmm_present 2>/dev/null)" = 1 ]; } || { echo "REFUSED: not the test VM and not a GitHub-hosted runner"; exit 9; }
W=$HOME/doctor-proxy; rm -rf "${W:?}"; mkdir -p "$W"; say() { echo "$*" | tee -a "$W/result.txt"; }
export PATH="$HOME/.local/bin:$PATH"; P=$HOME/Library/LaunchAgents/com.hyprial.mobe.daemon.plist
unset HTTP_PROXY HTTPS_PROXY NO_PROXY http_proxy https_proxy no_proxy
with() { HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9 NO_PROXY=localhost,127.0.0.1 "$@"; }
keys() { grep -cE '<key>(HTTP|HTTPS|NO)_PROXY</key>' "$P"; }
up() { for i in $(seq 1 40); do mobe daemon status --json 2>/dev/null | tr -d ' ' | grep -q '"running":true' && return 0; sleep 1; done; return 1; }
differs() { grep -c "differs from the rendered template" "$1"; }
cp "$P" "$W/before.plist"; with mobe daemon service install --yes > "$W/install.out" 2>&1; up || { say "BLOCKED: daemon not up"; exit 1; }
[ "$(keys)" = 3 ] || { say "BLOCKED: proxies not in the service file"; exit 1; }
with mobe doctor --json > "$W/same.json" 2>&1; mobe doctor --json > "$W/without.json" 2>&1
say "control, same proxies: mismatch reported $(differs "$W/same.json") (expect 0)"; say "without proxies: mismatch reported $(differs "$W/without.json") (issue #2595 says 1)"
p1=$(pgrep -f "mobe daemon run" | head -1); mobe doctor --fix --json > "$W/fix.json" 2>&1; say "doctor --fix exit $?"; up; p2=$(pgrep -f "mobe daemon run" | head -1)
say "proxy lines after --fix: $(keys) of 3 (issue #2595 says 0); pid $p1 -> $p2"
mobe daemon service install --yes > "$W/restore.out" 2>&1; up; cmp -s "$P" "$W/before.plist" && say "service file restored" || say "NOTE: service file is not the same as before the test"
