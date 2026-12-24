#!/bin/bash
# stop-miss-repro.sh - "agent stop" misses a worker that has just been replaced; does "mobe daemon restart" help?
#
# HOW TO RUN (macOS virtual machine, as the user that owns the mobe installation, daemon running as a service):
#   bash stop-miss-repro.sh
# It uses the existing Agents a1 (stopped and started here) and a2 (only watched). Both must be headless Claude Agents.
# BEFORE THE RUN: a1 and a2 must each have answered at least one message. An Agent that never talked does not come back
# after a daemon restart ("No conversation found", a separate known problem, #2542). If that happens to a2, step 5c says so.
# No network, no extra tools: /bin/bash 3.2 and the Python inside the mobe installation. It takes about 3 to 6 minutes.
#
# HOW A MISSED STOP IS RECOGNISED (all three together):
#   1. agent stop answered "ok" with a1 in "removed";
#   2. 10 s later "agent list" shows a1 as offline / not-running;
#   3. the worker process whose pid stands in the last worker.ready line of a1's log is still alive.
#
# HOW IT IS PROVOKED: SIGKILL to a1's worker (its process group), wait for the replacement's worker.ready line,
# send the request behind "mobe agent stop a1" ({"method":"agent.stop","params":{"name":"a1"}}) at once over the
# daemon's own socket. The command itself needs about a second to start, which is too late or too random.
#
# RESULT: one line per step, PASS / FAIL / BLOCKED, repeated at the end and in summary.txt:
#   1  worker killed, replacement ready, stop sent and answered
#   2  missed stop reproduced (BLOCKED: did not occur in 5 tries; steps 3 to 5 are then BLOCKED too)
#   3  a second "mobe agent stop a1" ends the process (FAIL is what we expect on current builds)
#   4  "mobe daemon restart", exactly as typed: exit code 0 and a new daemon pid
#   5a the missed process is gone    5b a1 does not start by itself within 60 s    5c a2 is as before, with a live worker
#   6  launchctl print and the daemon itself report the same pid
#   7  a1 is started again and idle
# Exit code: 0 = no FAIL among 4, 5a, 5b, 5c, 6, 7 and nothing BLOCKED; 1 = a FAIL there; 2 = something BLOCKED.
#
# RAW OUTPUT: $STOP_MISS_OUT, default ~/stop-miss-<UTC time>/ (timeline, every command's output, a1's new log lines).
#
# VARIABLES (none is needed on the virtual machine):
#   STOP_MISS_SKIP_VM_CHECK=1  skip the virtual machine check; only for trying the script in an isolated Linux home
#   STOP_MISS_DELAY=5  send the stop so many seconds after worker.ready; the stop then works, for trying the "no hit" path
#   STOP_MISS_MOBE, STOP_MISS_PYTHON  full paths if they are not found; STOP_MISS_LABEL  another launchd label
umask 022

if [ "${STOP_MISS_SKIP_VM_CHECK:-0}" != 1 ]; then
  vm=$(/usr/sbin/sysctl -n kern.hv_vmm_present 2>/dev/null)
  if [ "$vm" != 1 ]; then
    echo "BLOCKED: kern.hv_vmm_present is '$vm', not 1. This is not a virtual machine; nothing was touched."
    exit 2
  fi
fi

mobe=${STOP_MISS_MOBE:-}
[ -n "$mobe" ] || mobe=$(command -v mobe 2>/dev/null)
[ -n "$mobe" ] || mobe=$HOME/.local/bin/mobe
if [ ! -x "$mobe" ]; then echo "BLOCKED: mobe not found; set STOP_MISS_MOBE"; exit 2; fi

py=${STOP_MISS_PYTHON:-}
if [ -z "$py" ]; then
  py=$HOME/.local/share/uv/tools/mobe/bin/python
  [ -x "$py" ] || py=$(sed -n '1s/^#![[:space:]]*\([^[:space:]]*python[^[:space:]]*\).*$/\1/p' "$mobe")
fi
if [ -z "$py" ] || [ ! -x "$py" ]; then echo "BLOCKED: the Python of the mobe installation was not found; set STOP_MISS_PYTHON"; exit 2; fi

out=${STOP_MISS_OUT:-$HOME/stop-miss-$(date -u +%Y%m%dT%H%M%SZ)}
if [ -e "$out" ]; then echo "BLOCKED: $out exists already"; exit 2; fi
mkdir -p "$out" || exit 2

cat > "$out/stop_miss.py" <<'PYTHON'
"""Provoke a missed agent stop, then try the documented remedy. Called by stop-miss-repro.sh."""
import glob, hashlib, json, os, re, signal, socket, subprocess, sys, time, uuid

MOBE, OUT = sys.argv[1:3]
HOME = os.path.expanduser("~")
MOBE_HOME = os.environ.get("MOBE_HOME") or os.path.join(HOME, ".mobe")
STATE = os.environ.get("HARNESS_STATE_DIR") or os.path.join(MOBE_HOME, "state")
TRIES, DELAYS, BEGAN = 5, (0, 0, 0.03, 0, 0.06), time.time()
STEPS = ("1", "2", "3", "4", "5a", "5b", "5c", "6", "7")
results = {}


def say(*words):
    line = time.strftime("%H:%M:%S", time.gmtime()) + " +%6.1fs " % (time.time() - BEGAN) + " ".join(str(w) for w in words)
    print(line, flush=True)
    with open(os.path.join(OUT, "timeline.txt"), "a") as f: f.write(line + "\n")


def verdict(step, value, why):
    results[step] = (value, why); say("STEP", step, value, "-", why)


def run(*args, limit=200):
    """One command; its full output goes to commands.txt."""
    begun = time.time()
    try:
        p = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=limit)
        code, text = p.returncode, p.stdout
    except (OSError, subprocess.TimeoutExpired) as error: code, text = -1, repr(error)
    with open(os.path.join(OUT, "commands.txt"), "a") as f: f.write("$ %s   [exit %s, %.1f s]\n%s\n" % (" ".join(args), code, time.time() - begun, text))
    return code, text


def ask(method, **params):
    """One request to the daemon, the way the command line sends it."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.settimeout(60); c.connect(os.path.join(STATE, "daemon.sock"))
            c.sendall(json.dumps({"version": 1, "id": uuid.uuid4().hex, "method": method, "params": params}).encode() + b"\n"); data = b""
            while b"\n" not in data:
                part = c.recv(65536)
                if not part: return {}
                data += part
        return json.loads(data.split(b"\n", 1)[0].decode())
    except (OSError, ValueError): return {}


def daemon_pid():
    result = ask("ps").get("result") or {}
    source = result.get("daemon") if isinstance(result.get("daemon"), dict) else result
    return source.get("pid")


def shown(name):
    """(status, run state) of an Agent as the list shows it."""
    for row in (ask("agent.list").get("result") or {}).get("agents", []):
        if row.get("actor") == name or row.get("name") == name: return row.get("status"), (row.get("runState") or {}).get("state")
    return None, None


def logs(name):
    folder = os.path.join(glob.escape(STATE), "logs", "workers")
    return sorted(glob.glob(os.path.join(folder, "claude-%s.jsonl" % name)) + glob.glob(os.path.join(folder, "claude-%s.*.jsonl" % name)))


def events(name):
    """(time, event, pid) of all worker lines, oldest first."""
    found = []
    for path in logs(name):
        with open(path, "rb") as f: data = f.read()
        for line in data[:data.rfind(b"\n") + 1].splitlines():
            try: row = json.loads(line.decode("utf-8", "replace"))
            except ValueError: continue
            if row.get("event") in ("worker.started", "worker.ready", "worker.exited") and row.get("pid"): found.append((row.get("ts", ""), row["event"], row["pid"]))
    return sorted(found)


def new_events(name, offsets):
    """Worker lines written since the last call with the same offsets."""
    found = []
    for path in logs(name):
        try:
            with open(path, "rb") as f:
                size = os.fstat(f.fileno()).st_size; at = offsets.get(path, 0); f.seek(at if at <= size else 0); at = f.tell(); data = f.read()
        except OSError: continue
        whole = data[:data.rfind(b"\n") + 1]; offsets[path] = at + len(whole)
        for line in whole.splitlines():
            if b'"worker.' not in line: continue
            with open(os.path.join(OUT, "%s-new-log-lines.jsonl" % name), "ab") as f: f.write(line + b"\n")
            try: row = json.loads(line.decode("utf-8", "replace"))
            except ValueError: continue
            if row.get("pid"): found.append((row.get("event"), row["pid"]))
    return found


def command_of(pid):
    """Command line of a living process, else an empty string (zombies count as ended)."""
    p = subprocess.run(["ps", "-ww", "-o", "stat=,command=", "-p", str(pid)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
    text = p.stdout.strip()
    return "" if not text or text.startswith("Z") else text.split(None, 1)[-1]


def is_worker(pid):
    line = command_of(pid)
    return bool(line) and ("claude-agent-sdk" in line or "agent_sdk" in line)


def group_of(pid):
    """Living processes in the worker's process group (the worker, its Python and claude)."""
    rows = [l.split(None, 3) for l in subprocess.run(["ps", "-axo", "pid=,pgid=,stat=,command="], stdout=subprocess.PIPE, universal_newlines=True).stdout.splitlines()]
    return ["%s %s" % (r[0], r[3][:120]) for r in rows if len(r) == 4 and r[1] == str(pid) and not r[2].startswith("Z")]


def worker_of(name):
    """Pid of the Agent's living worker, from its own log."""
    for _, event, pid in reversed(events(name)):
        if event in ("worker.ready", "worker.started") and is_worker(pid): return pid
    return None


def wait(test, limit):
    begun = time.time()
    while time.time() - begun < limit:
        if test(): return round(time.time() - begun, 1)
        time.sleep(0.25)
    return None


def start_a1():
    if shown("a1")[1] == "idle" and worker_of("a1"): return True
    code, text = run(MOBE, "agent", "start", "claude", "--name", "a1", "--headless", "--json")
    ready = wait(lambda: shown("a1")[1] == "idle" and worker_of("a1"), 90)
    say("agent start a1: exit", code, "| idle after", ready, "s |", text.strip()[:300])
    return ready is not None


def attempt(number):
    """None: could not be carried out; 0: the stop worked; else the pid that was missed."""
    if not start_a1(): verdict("1", "BLOCKED", "a1 did not become idle; see commands.txt"); return None
    time.sleep(1); pid = worker_of("a1")
    if not pid or os.getpgid(pid) != pid: verdict("1", "BLOCKED", "a1's worker %s from the log is not alive or not the leader of its group" % pid); return None
    offsets = {}; new_events("a1", offsets); say("TRY", number, "kill worker", pid, "|", command_of(pid)[:160])
    try: os.killpg(pid, signal.SIGKILL)
    except OSError as error: verdict("1", "BLOCKED", "the worker could not be killed: %r" % error); return None
    killed = time.time(); ready = None
    while ready is None:
        if time.time() - killed > 60: verdict("1", "BLOCKED", "no worker.ready within 60 s after the kill"); return None
        time.sleep(0.002); ready = next((p for e, p in new_events("a1", offsets) if e == "worker.ready" and p != pid), None)
    logged = time.time(); time.sleep(float(os.environ.get("STOP_MISS_DELAY") or DELAYS[(number - 1) % len(DELAYS)])); sent = time.time(); answer = ask("agent.stop", name="a1"); told = time.time()
    result = answer.get("result") or {}; removed = "claude:a1" in (result.get("removed") or [])
    say("worker.ready of", ready, "%.1f s after the kill; stop sent %.3f s later, answered after %.2f s:" % (logged - killed, sent - logged, told - sent), json.dumps(answer.get("result") or answer))
    if not (result.get("ok") and removed): verdict("1", "FAIL", "agent stop did not answer ok with a1 removed: %s" % json.dumps(answer)[:200]); return 0
    verdict("1", "PASS", "try %d: worker %s killed, %s ready, stop answered ok" % (number, pid, ready))
    time.sleep(10); alive = is_worker(ready); row = shown("a1"); new_events("a1", offsets)
    say("10 s later: list shows", row, "| worker", ready, "alive:", alive)
    return ready if alive and row[1] == "not-running" else 0


def daemon_matches():
    if sys.platform != "darwin": return verdict("6", "BLOCKED", "no launchd on this system")
    label = os.environ.get("STOP_MISS_LABEL")
    if not label:
        real = os.path.realpath(MOBE_HOME); label = "com.hyprial.mobe.daemon"
        if real != os.path.realpath(os.path.join(HOME, ".mobe")): label += "." + hashlib.sha256(os.fsencode(real)).hexdigest()[:12]
    p = subprocess.run(["launchctl", "print", "gui/%d/%s" % (os.getuid(), label)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    kept = [l.strip() for l in p.stdout.splitlines() if re.match(r"\s*(pid|state|runs|last exit code|path|program)\s*=", l)] if p.returncode == 0 else [p.stdout.strip()[:300]]
    with open(os.path.join(OUT, "launchctl.txt"), "a") as f: f.write("%s [exit %s]\n%s\n" % (label, p.returncode, "\n".join(kept)))
    if p.returncode != 0: return verdict("6", "BLOCKED", "launchctl does not know %s: %s" % (label, kept[0]))
    found = re.search(r"^\s*pid\s*=\s*(\d+)", p.stdout, re.M); job = int(found.group(1)) if found else None; own = daemon_pid()
    verdict("6", "PASS" if job and job == own else "FAIL", "launchctl pid %s, the daemon's own pid %s" % (job, own))


def main():
    say("python", sys.version.split()[0], "| home", MOBE_HOME, "|", run(MOBE, "version")[1].strip().splitlines()[:1])
    old = daemon_pid(); first = shown("a2"); watcher = worker_of("a2"); say("daemon pid", old, "| a1", shown("a1"), "| a2", first, "worker", watcher)
    if not old: verdict("1", "BLOCKED", "the daemon does not answer on %s/daemon.sock" % STATE); return
    if shown("a1") == (None, None) or not logs("a1"): verdict("1", "BLOCKED", "there is no Claude Agent a1 with a worker log"); return
    if first[1] != "idle" or not watcher: verdict("5c", "BLOCKED", "a2 is not idle with a live worker before the test: %s" % (first,))
    missed = 0
    for number in range(1, TRIES + 1):
        missed = attempt(number)
        if missed is None or missed: break
        say("the stop worked, no hit in try", number)
        if time.time() - BEGAN > 240: say("240 s used, no further try"); break
    if not missed:
        why = "the test could not be carried out" if missed is None else "not provoked in %d tries (this does not prove that it cannot occur)" % number
        for step in ("2", "3", "4", "5a", "5b"): verdict(step, "BLOCKED", why)
        if "5c" not in results: verdict("5c", "BLOCKED", why + "; a2 now %s, worker %s, before %s" % (shown("a2"), worker_of("a2"), watcher))
        daemon_matches(); return
    verdict("2", "PASS", "try %d: the list shows a1 stopped, worker %s is alive" % (number, missed))
    code, text = run(MOBE, "agent", "stop", "a1", "--json"); time.sleep(8); gone = not is_worker(missed) and not group_of(missed)
    verdict("3", "PASS" if gone else "FAIL", "second stop: exit %s, %s; worker %s 8 s later: %s" % (code, text.strip()[:200], missed, "gone" if gone else "alive"))
    say("process group of the missed worker:", group_of(missed)); say("a2 before the restart:", shown("a2"), "worker", worker_of("a2"), "(at the beginning", watcher, ")")
    offsets = {}; new_events("a1", offsets); others = {}; new_events("a2", others)
    code, text = run(MOBE, "daemon", "restart"); done = time.time(); say("mobe daemon restart | exit", code, "| output:", text.strip()[:1500])
    waited = wait(daemon_pid, 60); new = daemon_pid(); say("the daemon answers", waited, "s after the command ended"); verdict("4", "PASS" if code == 0 and new and new != old else "FAIL", "exit %s, daemon pid %s -> %s" % (code, old, new))
    ended = wait(lambda: not is_worker(missed) and not group_of(missed), 30); say("left in its process group:", group_of(missed))
    verdict("5a", "BLOCKED" if gone else "FAIL" if ended is None else "PASS", "the second stop had already ended it" if gone else "worker %s and its process group: %s" % (missed, "still something alive 30 s after the restart" if ended is None else "gone (%.1f s after the command ended)" % ended))
    while time.time() - done < 60: time.sleep(0.5)
    again = new_events("a1", offsets); began = [p for e, p in again if e == "worker.started"]; row = shown("a1")
    verdict("5b", "PASS" if code == 0 and not began and row[1] == "not-running" else "BLOCKED" if code != 0 else "FAIL", "60 s after the restart: list shows %s, workers started since: %s" % (row, began))
    if "5c" not in results:
        ready = wait(lambda: shown("a2")[1] == "idle" and worker_of("a2"), 60)
        new_events("a2", others); path = os.path.join(OUT, "a2-new-log-lines.jsonl"); known = ready is None and os.path.exists(path) and "No conversation found" in open(path, errors="replace").read()
        verdict("5c", "BLOCKED" if known else "FAIL" if ready is None or shown("a2") != first else "PASS", ("known problem #2542, a2 has never talked and does not come back; " if known else "") + "a2 before %s, now %s; worker %s -> %s" % (first, shown("a2"), watcher, worker_of("a2")))
    daemon_matches()


try: main()
except Exception as error:
    say("ERROR", repr(error))
    import traceback
    with open(os.path.join(OUT, "error.txt"), "w") as f: traceback.print_exc(file=f)
finally:
    try:
        up = daemon_pid() and start_a1(); verdict("7", "PASS" if up else "FAIL", "a1 now %s, worker %s" % (shown("a1"), worker_of("a1")))
    except Exception as error: verdict("7", "FAIL", repr(error))
lines = ["STEP %-2s %s - %s" % (s, *results.get(s, ("BLOCKED", "not reached; see error.txt"))) for s in STEPS]
with open(os.path.join(OUT, "summary.txt"), "w") as f: f.write("\n".join(lines) + "\n")
print("\n== SUMMARY (%.0f s), raw output in %s" % (time.time() - BEGAN, OUT)); print("\n".join(lines))
values = [results.get(s, ("BLOCKED", ""))[0] for s in STEPS if s != "3"]
sys.exit(1 if "FAIL" in values else 2 if "BLOCKED" in values else 0)
PYTHON

PYTHONDONTWRITEBYTECODE=1 "$py" -I -B "$out/stop_miss.py" "$mobe" "$out"
exit $?
