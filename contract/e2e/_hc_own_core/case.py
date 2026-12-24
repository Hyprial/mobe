"""mobe never touches the user's own hc: a second hc on the same account stays as it is.

Started by run.sh in a sandbox without a network; it refuses to run anywhere else.  Real hc, real daemon, no model.

Decisions:
- The "user's own" hc is a stand-in inside this test's folder, with its own HC_SESSION, HC_SOCKET and XDG folders.  The
  account's default hc is never used, started, asked or stopped; the sandbox hides it.
- It shares XDG_RUNTIME_DIR and the user's folders with the daemon, as on a real account, and the daemon carries its
  HC_SESSION and HC_SOCKET, as when mobe is started inside a terminal of the user's hc.  If mobe obeyed them or cleaned
  up too much, this hc would be hit.
- The Agent is agy, because it needs neither a sign-in nor a model to start.  Its program is gate.py, which proves in
  the terminal itself that it is inside the sandbox and then becomes a `sleep`.  hc can start terminals through a system
  service, outside the sandbox that started hc; so nothing starts before gate.prove has shown that this is not so here.
- Version change: two released versions of hc.  The older one runs as mobe's core, under the environment that mobe
  itself builds, when the daemon starts.  The first Agent makes the supervisor see an older version in the answer to
  `hello`, and it runs `server restart` with the pinned hc (supervisor.py, _connect_old_core).  A stand-in that only
  reports an older version would leave out the part that matters here: which core a real restart reaches.
- A new version number alone does not prove the restart, because mobe could also stop the old core and start a new one.
  So the pinned hc is reached through a small script that writes down each command with its session and socket and then
  becomes the real program.  It refuses every socket but the one of mobe's core.
- Before each step that can stop, restart or end something, gate.own_socket checks the socket it is about.
- Every step first shows that mobe really did it, and only then compares the user's hc: core id, process number and
  start time of the core and of the program in its terminal, its holders, and that the terminal is live.
- Control: at the end this script itself ends the terminal of the user's hc.  The comparison must report it.

Exit code: 0 passed, 1 the user's hc was touched or the control was not noticed, 2 not measured, 3 refused.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate  # noqa: E402

SLEEP = ["/usr/bin/sleep", "3000"]
CALLS = Path("/p/hc-calls.log")
WRAPPER = """#!/bin/sh
printf '%s\\t%s\\t%s\\n' "$HC_SESSION" "$HC_SOCKET" "$*" >> {calls}
[ "$HC_SOCKET" = {socket} ] || {{ echo "REFUSED	$HC_SOCKET	$*" >> {calls}; exit 9; }}
exec {program} "$@"
"""


class Touched(Exception):
    """The user's own hc is not what it was."""


def born(pid):
    """Start time of a process of this sandbox, or None when it is gone."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except OSError:
        return None
    return None if fields[0] in "ZX" else fields[19]


def inside(pid, what):
    if not pid or gate.namespace(pid) != gate.namespace():
        raise SystemExit(f"REFUSED: {what} (process {pid}) is not in this sandbox")


def wait(check, seconds, what):
    end, last = time.monotonic() + seconds, None
    while time.monotonic() < end:
        try:
            last = check()
            if last:
                return last
        except Exception as error:  # noqa: BLE001
            last = f"{type(error).__name__}: {error}"
        time.sleep(0.2)
    raise RuntimeError(f"{what} did not happen within {seconds} s; last: {last}")


class UserHc:
    """The stand-in for the hc a user runs for themself, with one live terminal."""

    def __init__(self, program, work, folders):
        self.work, self.socket = work, str(work / "own/hc.sock")
        (work / "own").mkdir(mode=0o700)
        self.names = {"HC_SESSION": "users-own", "HC_SOCKET": self.socket}
        config = Path(folders["XDG_CONFIG_HOME"]) / "herdr-core"
        config.mkdir(mode=0o700, parents=True)
        (config / "config.toml").write_text("notes = false\n[notifications]\nenabled = false\n")
        gate.own_socket(self.socket, work)
        env = {name: os.environ[name] for name in ("PATH", "LANG", "TERM", "SHELL")} | folders | self.names
        subprocess.run([program, "server", "start"], env=env, cwd=work, check=True, timeout=30, capture_output=True)
        wait(lambda: gate.call(self.socket, "server.status"), 10, "the start of the user's hc")
        self.address = gate.call(
            self.socket, "terminal.run", argv=SLEEP, name="users-work", cwd=str(work), env={}, no_parent=True,
            no_notify=True, keep=False, rm=False, wait=False)["address"]
        time.sleep(1)
        self.first = self.look()
        inside(self.first["pid"], "the core of the user's hc")
        inside(self.first["program"], "the terminal of the user's hc")
        if self.first["state"] != "live":
            raise RuntimeError(f"the user's terminal does not run: {self.first}")

    def look(self):
        core = gate.call(self.socket, "server.status")
        terminal = gate.call(self.socket, "terminal.get", terminal=self.address)
        return {"core": core["core"]["id"], "pid": core["pid"], "born": born(core["pid"]),
                "holders": sorted(str(holder.get("pid")) for holder in core.get("holders", ())),
                "terminal": self.address, "state": terminal["state"], "program": terminal.get("pid"),
                "programBorn": born(terminal.get("pid"))}

    def compare(self, step):
        """Raise Touched unless everything is as at the beginning."""
        time.sleep(1)
        try:
            now = self.look()
        except (OSError, RuntimeError, ValueError) as error:
            raise Touched(f"{step}: the user's hc no longer answers: {type(error).__name__}: {error}") from error
        changed = {name: [self.first[name], now[name]] for name in now if now[name] != self.first[name]}
        if changed:
            raise Touched(f"{step}: {json.dumps(changed)}")

    def end_terminal(self):
        gate.own_socket(self.socket, self.work)
        gate.call(self.socket, "terminal.kill", terminal=self.address)
        wait(lambda: born(self.first["program"]) is None, 10, "the end of the user's program")


class Mobe:
    """One mobe home whose core is started in the older version, as an earlier mobe left it."""

    def __init__(self, tree, work, folders, user, old, new):
        from _daemon_runner import IsolatedDaemon
        from mobe.core.app.terminals import HcClient, installed_hc_executable, load_bundled_hc_lock
        from mobe.core.app.terminals.supervisor.environment import build_private_hc_environment, write_private_hc_config
        from mobe.kernel import hc_core_socket_path

        self.work, self.user, self.starts = work, user, 0
        self.daemon = IsolatedDaemon(tree / ".venv/bin/mobe", work / "m", "hc-own-core")
        self.daemon.env.update(folders | user.names)
        home = Path(self.daemon.env["MOBE_HOME"])
        home.mkdir(mode=0o700, parents=True)
        self.wanted = load_bundled_hc_lock().version
        self.socket = str(hc_core_socket_path(home.resolve()))
        self.client = HcClient(Path(self.socket))
        self.own()
        pinned = installed_hc_executable(self.wanted, home)
        pinned.parent.mkdir(mode=0o700, parents=True)
        pinned.write_text(WRAPPER.format(calls=CALLS, socket=self.socket, program=new))
        pinned.chmod(0o700)
        write_private_hc_config(home)
        env = build_private_hc_environment(home, self.daemon.env)
        if env["HC_SOCKET"] != self.socket or env["XDG_RUNTIME_DIR"] != folders["XDG_RUNTIME_DIR"]:
            raise SystemExit("REFUSED: mobe's core would not be in this test's folder")
        subprocess.run([old, "server", "start"], env=env, cwd=work, check=True, timeout=30, capture_output=True)
        self.old = wait(self.client.hello, 10, "the start of the older hc").version
        inside(self.client.server_status().pid, "the older hc")
        if self.old == self.wanted:
            raise RuntimeError(f"both programs are hc {self.old}; the version change needs an older one")

    def own(self):
        """Called before everything that makes mobe stop, restart or end something of its hc."""
        gate.own_socket(self.socket, self.work)
        if os.path.realpath(self.socket) == os.path.realpath(self.user.socket):
            raise SystemExit("REFUSED: mobe's hc and the user's hc have the same socket")

    def run(self, *words):
        self.own()
        return self.daemon.command(*words, "--json", timeout=90)

    def core(self):
        status = self.client.server_status()
        inside(status.pid, "mobe's hc")
        return status.pid, born(status.pid)

    def program(self):
        """Process of the Agent's one live terminal."""
        live = [terminal for terminal in self.client.terminal_list(all=False) if terminal.state == "live"]
        if len(live) != 1 or not live[0].pid:
            raise RuntimeError(f"expected one live terminal: {[terminal.state for terminal in live]}")
        inside(live[0].pid, "the Agent's terminal")
        return live[0].pid, born(live[0].pid)

    def start_agent(self):
        self.run("agent", "start", "agy", "--name", "worker", "--cwd", str(self.work / "project"))
        self.starts += 1
        wait(lambda: self.proven() == self.starts, 20, "the proof that the Agent's program is inside the sandbox")
        return wait(self.program, 20, "the start of the Agent's program")

    def proven(self):
        """How many Agent programs showed, in their own terminal, this network namespace and no way out."""
        rows = [row for row in map(json.loads, Path(gate.LOG).read_text().splitlines()) if row["program"] == "agy"]
        if any(not row["allowed"] for row in rows):
            raise SystemExit(f"REFUSED: an Agent's program ran outside the sandbox: {rows}")
        return len(rows)

    def restarts(self):
        return [line for line in CALLS.read_text().splitlines() if line.endswith("\tserver restart")] if CALLS.exists() else []


def gone(process):
    return lambda: born(process[0]) != process[1]


def version_change(mobe):
    before = mobe.core()
    mobe.own()
    mobe.daemon.start()
    mobe.run("agent", "create", "--name", "worker")
    mobe.start_agent()
    now = mobe.client.hello().version
    if now != mobe.wanted or not mobe.restarts():
        raise RuntimeError(f"no version change through `server restart`: hc {now}, commands: {CALLS.read_text()}")
    return f"hc {mobe.old} -> {now} by `server restart`; core process {before[0]} -> {mobe.core()[0]}"


def stop_when_idle(mobe):
    core, program = mobe.core(), mobe.program()
    mobe.run("agent", "stop", "worker")
    wait(gone(program), 20, "the end of the Agent's program")
    wait(gone(core), 30, "the stop of mobe's idle hc")
    return f"core process {core[0]} ended with its last terminal"


def daemon_end(mobe):
    mobe.start_agent()
    pid = mobe.daemon.ps()["daemon"]["pid"]
    daemon = pid, born(pid)
    if daemon[1] is None:
        raise RuntimeError(f"the daemon process {pid} is not visible here")
    mobe.run("daemon", "stop")
    wait(gone(daemon), 30, "the end of the daemon")
    return f"daemon process {pid} ended"


def agent_deletion(mobe):
    mobe.own()
    mobe.daemon.start()
    program = wait(mobe.program, 30, "the Agent's program after the daemon's start")
    mobe.run("agent", "destroy", "worker", "--yes")
    wait(gone(program), 30, "the end of the deleted Agent's program")
    left = [row.get("actor") for row in mobe.run("agent", "list")["agents"]]
    if "worker" in left:
        raise RuntimeError(f"the Agent is still listed: {left}")
    return f"program {program[0]} ended and the Agent is gone"


def main(tree, old, new, work):
    if any(name.startswith("HC_") for name in os.environ):
        raise SystemExit("REFUSED: a variable of another hc is set")
    os.umask(0o077)
    work.mkdir()
    gate.prepare({"agy": "/p/agy-program"})
    gate.prove(str(new), str(work / "proof"))
    sys.path[:0] = [str(tree / "contract/e2e")]
    account = work / "user"
    folders = {"HOME": str(account), "XDG_RUNTIME_DIR": str(work / "rt"), "XDG_CONFIG_HOME": str(account / ".config"),
               "XDG_STATE_HOME": str(account / ".local/state"), "XDG_DATA_HOME": str(account / ".local/share"),
               "XDG_CACHE_HOME": str(account / ".cache")}
    for folder in (*folders.values(), str(work / "project")):
        Path(folder).mkdir(parents=True, exist_ok=True)
    user = UserHc(str(new), work, folders)
    print("USER'S HC", json.dumps(user.first), flush=True)
    mobe = Mobe(tree, work, folders, user, str(old), str(new))

    for step in (version_change, stop_when_idle, daemon_end, agent_deletion):
        name = step.__name__.replace("_", " ")
        try:
            done = step(mobe)
        except Exception:
            user.compare(f"{name} (which failed)")
            raise
        user.compare(name)
        print(f"PASS {name}: {done}; the user's hc is unchanged", flush=True)
    calls = CALLS.read_text()
    if "REFUSED" in calls:
        raise Touched(f"mobe called hc for another socket:\n{calls}")
    print("mobe's hc commands (session, socket, command):\n" + calls, flush=True)

    user.end_terminal()
    try:
        user.compare("control")
    except Touched as noticed:
        print(f"PASS control: the script ended the user's terminal and the comparison reports it: {noticed}")
        return 0
    raise Touched("control: the script ended the user's terminal and the comparison did not notice")


if __name__ == "__main__":
    try:
        code = main(*map(Path, sys.argv[1:5]))
    except SystemExit as refused:
        print(refused)
        code = 3
    except Touched as error:
        print(f"FAIL {error}")
        code = 1
    except Exception as error:  # noqa: BLE001
        print(f"NOT MEASURED: {type(error).__name__}: {str(error)[-3000:]}")
        code = 2
    sys.exit(code)
