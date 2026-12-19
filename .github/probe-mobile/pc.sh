#!/bin/bash
# Temporary probe (branch probe/mobile-g1-g3 only): one isolated PC daemon home
# with a loopback lab DERP relay, a fabricated OIDC binding (no real account),
# one test agent and one seeded direct conversation.
# Usage: pc.sh up <work-dir>; then source <work-dir>/pc.env and call `pcm ...`.
set -euo pipefail

cmd="${1:?usage: pc.sh up <work-dir>}"
W="${2:?usage: pc.sh up <work-dir>}"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
PY="$REPO/.venv/bin/python"
MOBE="$REPO/.venv/bin/mobe"

[[ "$cmd" == "up" ]] || { echo "unknown command $cmd" >&2; exit 2; }
mkdir -p "$W/bin" "$W/logs"
HOME_DIR="$W/pc-home"

export GOTELEMETRY=off GOFLAGS=-mod=readonly
(cd "$REPO/sidecar/mobe-tailcat" && go build -trimpath -o "$W/bin/mobe-tailcat" ./cmd/mobe-tailcat \
  && go build -trimpath -o "$W/bin/mobe-tailcat-labrelay" ./cmd/mobe-tailcat-labrelay)

(sleep 100000 | "$W/bin/mobe-tailcat-labrelay" -bind 127.0.0.1 -advertise-host 127.0.0.1 \
  >"$W/relay.out" 2>"$W/logs/relay.err") </dev/null >/dev/null 2>&1 &
for _ in $(seq 1 60); do [[ -s "$W/relay.out" ]] && break; sleep 0.5; done
[[ -s "$W/relay.out" ]] || { echo "relay emitted no DERP config" >&2; cat "$W/logs/relay.err" >&2; exit 1; }
DERP="$("$PY" -c 'import json,sys; print(json.dumps(json.loads(open(sys.argv[1]).readline())["derp"]))' "$W/relay.out")"
DERP_PORT="$("$PY" -c 'import json,sys; print(json.loads(sys.argv[1])["derpPort"])' "$DERP")"

"$PY" - "$REPO" "$HOME_DIR" "$W/bin/mobe-tailcat" <<'PY'
import importlib.util, os, sys
from pathlib import Path
repo, home = Path(sys.argv[1]), Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("v", repo / "scripts/verify/verify_mobile_live_e2e.py")
v = importlib.util.module_from_spec(spec); spec.loader.exec_module(v)
env = {k: val for k, val in os.environ.items() if not k.startswith("MOBE_")}
env["MOBE_TAILCAT_BINARY"] = sys.argv[3]
v._bootstrap_pc_home(sys.executable, repo / "src", home, "pc-a", env)
PY

cat >"$W/pc.env" <<EOF
export MOBE_HOME="$HOME_DIR"
export MOBE_TAILCAT_BINARY="$W/bin/mobe-tailcat"
export MOBE_TAILCAT_DERP='$DERP'
export PROBE_DERP_PORT="$DERP_PORT"
pcm() { "$MOBE" "\$@"; }
EOF
# shellcheck disable=SC1091
source "$W/pc.env"
nohup "$MOBE" daemon run </dev/null >"$W/logs/daemon.log" 2>&1 &
echo $! >"$W/daemon.pid"

ready=0
for _ in $(seq 1 180); do
  "$MOBE" daemon status --json >"$W/status.json" 2>/dev/null || true
  if "$PY" -c 'import json,sys; s=json.load(open(sys.argv[1])); i=s.get("daemon") if isinstance(s.get("daemon"),dict) else s; sys.exit(0 if s.get("ok") and i.get("running") and i.get("owner")=="alice" else 1)' "$W/status.json" 2>/dev/null \
     && [[ -s "$HOME_DIR/state/tailcat/address" ]]; then ready=1; break; fi
  if ! kill -0 "$(cat "$W/daemon.pid")" 2>/dev/null; then echo "daemon exited early" >&2; tail -n 80 "$W/logs/daemon.log" >&2; exit 1; fi
  sleep 1
done
(( ready == 1 )) || { echo "daemon not ready" >&2; tail -n 60 "$W/logs/daemon.log" >&2; exit 1; }

sleep 5
"$MOBE" agent create --name probe-agent --json >"$W/agent.json"
AGENT_URI="$("$PY" -c 'import json,sys; d=json.load(open(sys.argv[1])); a=d.get("agent") if isinstance(d.get("agent"),dict) else {}; print(d.get("actor") or d.get("agentUri") or a.get("uri") or a.get("actor") or "probe-agent")' "$W/agent.json")"
echo "export PROBE_AGENT_URI='$AGENT_URI'" >>"$W/pc.env"
"$MOBE" message send --from user:alice --to "$AGENT_URI" --summary "seed" --json "seed-hello-from-pc" >"$W/seed.json"
"$MOBE" message conversation list --json >"$W/conversations-before.json"
echo "PC up: agent=$AGENT_URI derp_port=$DERP_PORT"
