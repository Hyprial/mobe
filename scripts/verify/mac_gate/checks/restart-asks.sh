#!/bin/bash
# Runs only in the disposable Mac VM or on a GitHub-hosted runner. Does `mobe daemon restart`, typed in a real terminal while a2 is working,
# list the turn and ask first? n must leave the daemon alone, y must restart it. The control is a2 idle: no question.
# Usage: bash restart-asks.sh KIT_DIR   (KIT_DIR holds scripts/ and run/). About 2 minutes. Result: ~/restart-asks/result.txt
set -u
{ [ "${GITHUB_ACTIONS:-}" = true ] && [ "${RUNNER_ENVIRONMENT:-}" = github-hosted ]; } || { [ "$(id -un)" = admin ] && [ "$(sysctl -n kern.hv_vmm_present 2>/dev/null)" = 1 ]; } || { echo "REFUSED: not the test VM and not a GitHub-hosted runner"; exit 9; }
B=${1:?kit dir}; PY=$B/python/bin/python3.12; [ -x "$PY" ] && [ -f "$B/scripts/model.py" ] || { echo "BLOCKED: kit not found"; exit 1; }
. "$B/scripts/env.sh"
W=$HOME/restart-asks; rm -rf "${W:?}"; mkdir -p "$W"
stopmodel() { p=$(cat "$B/run/model.pid" 2>/dev/null); [ -n "$p" ] && ps -o command= -p "$p" | grep -q "model" && kill "$p"; sleep 1; }
startmodel() { nohup "$PY" -I -B "$1" 18912 "$W/model.log" > "$W/model.err" 2>&1 < /dev/null & echo $! > "$B/run/model.pid"; sleep 2; }
/usr/bin/sed 's/^        N\[0\] += 1$/        N[0] += 1; time.sleep(120 if "SLOWTURN" in json.dumps((q.get("messages") or [None])[-1]) else 0)/' "$B/scripts/model.py" > "$W/slow_model.py"
grep -q SLOWTURN "$W/slow_model.py" || { echo "BLOCKED: slow model not made"; exit 1; }
stopmodel; startmodel "$W/slow_model.py"
cat > "$W/ask.py" <<'PY'
import json, os, pty, re, select, subprocess, sys, time
W = sys.argv[1]
def say(s):
    print(s, flush=True); open(W + "/result.txt", "a").write(s + "\n")
def status():
    p = subprocess.run(["mobe", "ps", "--json"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    try: return json.loads(p.stdout)
    except ValueError: return {}
def find(o, key):
    if isinstance(o, dict):
        if key in o: yield o
        for v in o.values(): yield from find(v, key)
    elif isinstance(o, list):
        for v in o: yield from find(v, key)
def busy(): return [r.get("name") for r in find(status(), "inFlight") if r["inFlight"]]
def pid():
    p = subprocess.run(["pgrep", "-f", "mobe daemon run"], capture_output=True, text=True); return p.stdout.split()
def terminal(answer, limit=150):
    """Type the command in a pseudo-terminal; answer only if a [y/N] question appears."""
    child, fd = pty.fork()
    if child == 0: os.execvp("mobe", ["mobe", "daemon", "restart"])
    text, asked, end, code = "", False, time.time() + limit, None
    while time.time() < end:
        if select.select([fd], [], [], 0.5)[0]:
            try: part = os.read(fd, 4096)
            except OSError: part = b""
            if not part: break
            text += part.decode("utf-8", "replace")
        if not asked and re.search(r"\[y/N\]", text):
            asked = True; os.write(fd, answer.encode() + b"\n")
    else: os.kill(child, 9)
    code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    open(W + "/terminal.txt", "a").write("=== answer %s, asked %s, exit %s\n%s\n" % (answer, asked, code, text)); return asked, code, text
def wait(test, limit):
    end = time.time() + limit
    while time.time() < end:
        if test(): return True
        time.sleep(1)
    return False
def send():
    p = subprocess.run(["mobe", "message", "send", "--from", "a1", "--to", "a2", "--summary", "SLOWTURN", "SLOWTURN", "--json"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    say("send exit %s" % p.returncode); return wait(busy, 40)
if busy(): say("BLOCKED: an Agent is already busy"); sys.exit(1)
if not send(): say("BLOCKED: a2 never became busy"); sys.exit(1)
say("busy: %s" % busy()); before = pid(); asked, code, text = terminal("n"); after = pid()
say("%s n: asked %s, exit %s, pid %s -> %s, names a2: %s" % ("PASS" if asked and code != 0 and before == after and "a2" in text else "FAIL", asked, code, before, after, "a2" in text))
if not busy(): say("BLOCKED: the turn ended before the second question"); sys.exit(1)
before = pid(); asked, code, text = terminal("y"); after = pid()
say("%s y: asked %s, exit %s, pid %s -> %s" % ("PASS" if asked and code == 0 and before != after else "FAIL", asked, code, before, after))
PY
"$PY" -I -B "$W/ask.py" "$W"
stopmodel; startmodel "$B/scripts/model.py"
sleep 15
cat > "$W/idle.py" <<'PY'
import sys
src = open(sys.argv[1] + "/ask.py").read().split("if busy(): say(")[0]; exec(src)
if not wait(lambda: not busy(), 60): say("BLOCKED: still busy, no idle control"); sys.exit(1)
before = pid(); asked, code, text = terminal("n"); after = pid()
say("%s idle control: asked %s, exit %s, pid %s -> %s" % ("PASS" if not asked and code == 0 and before != after else "FAIL", asked, code, before, after))
PY
"$PY" -I -B "$W/idle.py" "$W"
echo "== $W/result.txt"; cat "$W/result.txt"
