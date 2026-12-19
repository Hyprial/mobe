#!/bin/bash
# Temporary probe (branch probe/mobile-g1-g3 only): drive the packaged app on one
# virtual target through launch, pair/connect and chat, and record a verdict per
# step in $OUT/steps.tsv. A step whose prerequisite failed is BLOCKED.
# Usage: drive.sh <android|ios> <device-id> <out-dir> <pc-work-dir>
set -uo pipefail

PLATFORM="$1"; DEV="$2"; OUT="$3"; W="$4"
HERE="$(cd "$(dirname "$0")" && pwd)"
FLOWS="$HERE/flows"
mkdir -p "$OUT/shots" "$OUT/hier" "$OUT/pc" "$OUT/maestro"
# shellcheck disable=SC1091
source "$W/pc.env"
STEPS="$OUT/steps.tsv"
printf 'step\tverdict\tnote\n' >"$STEPS"
rec() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" >>"$STEPS"; echo "STEP $1 => $2 ($3)"; }

shot() {
    if [[ "$PLATFORM" == android ]]; then
        adb -s "$DEV" exec-out screencap -p >"$OUT/shots/$1.png" </dev/null
    else
        xcrun simctl io "$DEV" screenshot "$OUT/shots/$1.png" >/dev/null 2>&1 </dev/null
    fi
}
hier() { maestro --device "$DEV" hierarchy >"$OUT/hier/$1.json" 2>/dev/null </dev/null || true; }
flow() {
    local name="$1"; shift
    local args=()
    for kv in "$@"; do args+=(-e "$kv"); done
    maestro --device "$DEV" test ${args[@]+"${args[@]}"} --debug-output "$OUT/maestro/$name" "$FLOWS/$name.yaml" \
        >"$OUT/maestro/$name.log" 2>&1 </dev/null
}
fail_dump() { shot "fail-$1"; hier "fail-$1"; }
pcj() { pcm "$@" --json 2>>"$OUT/pc/cli-stderr.log"; }
INTRO=""; SHORT=""
sanitize() {
    # Pairing material must not leave the runner: drop maestro debug bundles and scrub logs.
    find "$OUT/maestro" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} + 2>/dev/null || true
    for f in "$OUT"/maestro/*.log "$OUT"/hier/*.json; do
        [[ -f "$f" ]] || continue
        P_INTRO="$INTRO" P_SHORT="$SHORT" perl -0pi -e 'for my $k ("P_INTRO","P_SHORT") { my $v=$ENV{$k}; next unless length($v)>3; s/\Q$v\E/<redacted>/g }' "$f"
    done
}
trap sanitize EXIT

launch() {
    if [[ "$PLATFORM" == android ]]; then
        adb -s "$DEV" shell am start -W -n app.mobe.mobile/.MainActivity >"$OUT/am-start.log" 2>&1 </dev/null
    else
        xcrun simctl launch "$DEV" app.mobe.mobile >"$OUT/launch.log" 2>&1 </dev/null
    fi
}

# ---- G1 launch ------------------------------------------------------------
launch
sleep 12
shot g1-launch
hier g1-launch
if flow unpaired; then
    rec G1-launch PASS "app process up; unpaired pairing shell visible (配对并连接目标电脑)"
else
    fail_dump g1; rec G1-launch FAIL "pairing shell text not visible within 60s"
    for s in G2-pair G2-connect G2-reads G3-send G3-receive; do rec "$s" BLOCKED "G1 failed"; done
    exit 0
fi

# ---- Evidence: can the unpaired pairing form scroll? ----------------------
flow scroll-probe || true
shot g1-after-scroll
if [[ "$PLATFORM" == android ]]; then
    adb -s "$DEV" shell input swipe 540 1900 540 500 400 </dev/null; sleep 1; shot g1-after-adb-swipe
fi

# ---- G2 pair ---------------------------------------------------------------
pcj mobile pair >"$W/pair.json"
INTRO="$(jq -r .introCode "$W/pair.json")"; SHORT="$(jq -r .shortCode "$W/pair.json")"
echo "::add-mask::$INTRO"; echo "::add-mask::$SHORT"; echo "::add-mask::$(jq -r .pairingCode "$W/pair.json")"
[[ -n "$INTRO" && "$INTRO" != null ]] || { rec G2-pair FAIL "mobe mobile pair returned no introCode"; exit 0; }
t0=$SECONDS
pair_ui() {
    if [[ "$PLATFORM" == android ]]; then flow pair INTRO="$INTRO" SHORT="$SHORT"; return; fi
    # iOS: page is clipped (legacy 320x480 + overflow hidden); reach controls through the
    # keyboard accessory bar: textarea -> Next -> label input -> Return submits form 1.
    flow ios-intro INTRO="$INTRO" || return 1
    hier ios-after-intro
    flow ios-next-enter || return 1
    sleep 4; hier ios-after-import; shot ios-after-import
    # Form 2: focus textarea again, Next x3 (label, select, short code), type, Return.
    maestro --device "$DEV" test --debug-output "$OUT/maestro/refocus" "$FLOWS/ios-refocus.yaml" >"$OUT/maestro/refocus.log" 2>&1 </dev/null || return 1
    for i in 1 2 3; do flow ios-next || return 1; hier "ios-next-$i"; done
    flow ios-type-enter SHORT="$SHORT"
}
if pair_ui; then
    shot g2-pending
    client=""
    for _ in $(seq 1 60); do
        pcj mobile status >"$W/status-pending.json"
        client="$(jq -r '.pending.clientPublic // empty' "$W/status-pending.json")"
        [[ -n "$client" ]] && break
        sleep 1
    done
    if [[ -n "$client" ]]; then
        pcj mobile confirm "$client" >"$W/confirm.json"
        jq '{ok,status}' "$W/confirm.json" >"$OUT/pc/confirm.json"
        rec G2-pair PASS "app reached 等待目标电脑确认; PC saw pending client and confirmed ($(jq -r .status "$W/confirm.json"))"
    else
        fail_dump g2-pair; rec G2-pair FAIL "PC never saw a pending clientPublic within 60s"
    fi
else
    fail_dump g2-pair; rec G2-pair FAIL "pair flow failed (see maestro/pair.log)"
fi
if ! grep -q "G2-pair	PASS" "$STEPS"; then
    for s in G2-connect G2-reads G3-send G3-receive; do rec "$s" BLOCKED "G2-pair failed"; done
    exit 0
fi

# ---- G2 connect ------------------------------------------------------------
if flow connect; then
    sleep 5
    shot g2-connected
    hier g2-connected
    pcj mobile status >"$W/status-bound.json"
    jq '{generation, pending: (.pending.status // null), bindings: [.bindings[]? | {status}]}' "$W/status-bound.json" >"$OUT/pc/status-bound.json"
    rec G2-connect PASS "已连接 badge shown $((SECONDS - t0))s after pairing started; PC bindings=$(jq '.bindings|length' "$W/status-bound.json")"
else
    fail_dump g2-connect; rec G2-connect FAIL "已连接 not shown within 90s (see maestro/connect.log)"
    for s in G2-reads G3-send G3-receive; do rec "$s" BLOCKED "G2-connect failed"; done
    exit 0
fi

# ---- G2 reads: conversations.list (+ daemon.status) through the bridge ------
PEER_NAME="probe-agent"
if flow open-chat PEER="agent:alice:.*"; then
    shot g2-chat-open
    hier g2-chat-open
    rec G2-reads PASS "chat list showed the seeded conversation (row labelled with raw agent URI, not $PEER_NAME) (conversations.list via bridge); conversation opened"
else
    shot g2-chat-list; hier g2-chat-list
    rec G2-reads FAIL "seeded conversation $PEER_NAME not visible/openable within 60s"
    for s in G3-send G3-receive; do rec "$s" BLOCKED "G2-reads failed"; done
    exit 0
fi

# ---- G3 send from phone ----------------------------------------------------
MARK="probe-phone-$(date +%s)"
if flow send MARK="$MARK"; then
    shot g3-sent
    found=0
    for _ in $(seq 1 30); do
        pcj message conversation list >"$W/conversations-after.json"
        if grep -q "$MARK" "$W/conversations-after.json"; then found=1; break; fi
        for cid in $(jq -r '.conversations[]?.conversationId' "$W/conversations-after.json"); do
            pcj message history --conversation "$cid" >"$W/history-$cid.json"
            grep -q "$MARK" "$W/history-$cid.json" && { found=1; cp "$W/history-$cid.json" "$OUT/pc/history-after-send.json"; }
        done
        (( found == 1 )) && break
        sleep 2
    done
    if (( found == 1 )); then rec G3-send PASS "marker typed on phone found in PC message history"
    else rec G3-send FAIL "phone showed marker but PC history lacks it after 60s"; fi
else
    fail_dump g3-send; rec G3-send FAIL "send flow failed (see maestro/send.log)"
fi

# ---- G3 receive: PC-side message arrives on phone without navigation ---------
MARK2="probe-pc-$(date +%s)"
pcj message send --from user:alice --to "$PROBE_AGENT_URI" --summary "pc marker" "$MARK2" >"$W/pc-send.json"
jq '{ok}' "$W/pc-send.json" >"$OUT/pc/pc-send.json"
t1=$SECONDS
if flow receive MARK="$MARK2"; then
    shot g3-received
    rec G3-receive PASS "PC-sent marker appeared in the open conversation without navigation after $((SECONDS - t1))s"
else
    fail_dump g3-receive
    for cid in $(pcj message conversation list | jq -r ".conversations[]?.conversationId"); do
        pcj message history --conversation "$cid" >"$W/h2-$cid.json"
        grep -q "$MARK2" "$W/h2-$cid.json" && grep -q "$MARK" "$W/h2-$cid.json" && cp "$W/h2-$cid.json" "$OUT/pc/history-after-pc-send.json" || true
    done
    if flow refresh MARK="$MARK2"; then shot g3-after-refresh; why="appears only after tapping 刷新消息 (live stream not delivering)"
    else shot g3-after-refresh; why="not shown even after tapping 刷新消息"; fi
    rec G3-receive FAIL "PC-sent marker not shown within 90s without navigation; $why"
fi
exit 0
