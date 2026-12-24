"""Member reports from real processes over the platform's real local IPC (#2723).

- The bound program is a real process, and each reporter is a real process that
  opens the relay itself, so the operating system names the caller.
- A Windows virtual environment's ``python.exe`` starts the interpreter as a
  child process. ``_python`` names the interpreter itself there, so a process
  started with it is one level below its starter on every platform.
"""

import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe import __version__
from mobe.core.app.terminals.carrier import MemberCarrierBinding, MemberCarrierRelay
from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from mobe.kernel import CHANNEL_PROTOCOL_VERSION, ipc_errors, listen_local_ipc, process_birth_identity
from tests.daemon.harnesses.interactive.claude_connector.test_production import authority as authority
from tests.daemon.harnesses.interactive.claude_connector.test_production import rig as rig
from tests.daemon.harnesses.interactive.member_channel.inbox_support import open_member_inbox

HELLO = "agent.member.carrier.hello"
REPORT = """
import json, os, sys
from pathlib import Path
from mobe.core.edge.api.mcp.api import DaemonRequestRejected
from mobe.core.edge.api.mcp.unix import UnixDaemonConnection
request = json.load(sys.stdin)
try:
    answer = UnixDaemonConnection(Path(request["path"]))._request_sync(request["method"], request["params"], None)
    print(json.dumps({"ready": answer["ready"], "pid": os.getpid()}))
except DaemonRequestRejected as error:
    print(json.dumps({"code": error.code, "pid": os.getpid()}))
"""
RELAYED = """
import subprocess, sys
sys.exit(subprocess.run([sys.argv[1], "-c", sys.argv[2]], stdin=sys.stdin).returncode)
"""
HARNESS = """
import json, os, subprocess, sys
config = sys.argv[sys.argv.index("--mcp-config") + 1]
server = json.load(open(config, encoding="utf-8"))["mcpServers"]["mobe"]
child = subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         env={**os.environ, **server["env"]})
def send(message):
    child.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\\n")
    child.stdin.flush()
send({"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {},
      "clientInfo": {"name": "fixture", "version": "1"}}})
child.stdout.readline()
send({"method": "notifications/initialized"})
for _ in child.stdout:
    pass
"""


def _python():
    if sys.platform == "win32":
        return sys._base_executable, {**os.environ, "__PYVENV_LAUNCHER__": sys.executable}
    return sys.executable, dict(os.environ)


@pytest.fixture
def home(tmp_path_factory):
    """A short directory: a Unix socket path is limited to about 100 bytes."""
    return tmp_path_factory.mktemp("m")


@contextmanager
def _relay(home, pid):
    binding = MemberCarrierBinding("agent-a", "editor", "launch", "session-a", pid, process_birth_identity(pid))
    token = secrets.token_hex(32)
    with open_member_inbox(home) as inbox, MemberCarrierRelay(
        home / "relay" / "m", binding, current=lambda: binding, daemon_epoch="epoch",
        token_digest=hashlib.sha256(token.encode()).digest(), inbox=inbox, drain_member_turns=lambda: None,
    ) as relay:
        yield relay, json.dumps({"path": str(relay.path), "method": HELLO, "params": {
            "actor": "agent-a", "member": "editor", "sessionRef": "session-a", "producerEpoch": uuid4().hex,
            "reportToken": token, "channelProtocolVersion": CHANNEL_PROTOCOL_VERSION,
            "channelBuildVersion": __version__, "capabilities": {
                "wholeSessionTurns": True, "preparation": True, "permissionWait": False, "producerActivity": False,
            },
        }})


def _run(argv, frame, environment):
    done = subprocess.run(argv, input=frame, env=environment, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_a_child_of_the_bound_program_reports_and_can_be_replaced(home):
    python, environment = _python()
    with _relay(home, os.getpid()) as (relay, frame):
        first = _run([python, "-c", REPORT], frame, environment)
        assert first.get("ready") is True, first
        assert relay.reports.ready and relay._report_peer[0] == first["pid"]
        second = _run([python, "-c", REPORT], frame, environment)
        assert second.get("ready") is True, second
        assert relay._report_peer[0] == second["pid"] != first["pid"]


def test_other_processes_with_the_right_token_are_refused(home):
    python, environment = _python()
    with subprocess.Popen([python, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE) as bound:
        try:
            with _relay(home, bound.pid) as (relay, frame):
                sibling = _run([python, "-c", REPORT], frame, environment)
                assert sibling["code"] == ipc_errors.CALLER_NOT_AUTHORIZED
                assert not relay.reports.ready
        finally:
            bound.kill()


def test_a_grandchild_with_the_right_token_is_refused(home):
    python, environment = _python()
    with _relay(home, os.getpid()) as (relay, frame):
        below = _run([python, "-c", RELAYED, python, REPORT], frame, environment)
        assert below["code"] == ipc_errors.CALLER_NOT_AUTHORIZED
        assert not relay.reports.ready


@pytest.mark.skipif(sys.platform != "win32", reason="only a Windows pipe reports its client PID apart from the peer")
def test_an_unreadable_pipe_client_pid_is_refused(home, monkeypatch):
    import win32pipe

    def unreadable(_handle):
        raise OSError("client PID unavailable")

    monkeypatch.setattr(win32pipe, "GetNamedPipeClientProcessId", unreadable)
    python, environment = _python()
    with _relay(home, os.getpid()) as (relay, frame):
        answer = _run([python, "-c", REPORT], frame, environment)
        assert answer["code"] == ipc_errors.CALLER_NOT_AUTHORIZED
        assert not relay.reports.ready


def test_an_endpoint_left_by_an_ended_daemon_is_replaced(home):
    from mobe.kernel import secure_private_directory

    secure_private_directory(home / "relay", create=True)
    listen_local_ipc(home / "relay" / "m").close()
    if sys.platform == "win32":
        assert (home / "relay" / "m").is_file()
    python, environment = _python()
    with _relay(home, os.getpid()) as (_, frame):
        assert _run([python, "-c", REPORT], frame, environment).get("ready") is True


def test_a_launched_terminal_agent_becomes_ready(rig, monkeypatch, tmp_path):
    """The connector, its private files, the reporter program and the relay are the production ones."""
    python, environment = _python()
    script = tmp_path / "harness.py"
    script.write_text(HARNESS, encoding="utf-8")
    log = (tmp_path / "harness.log").open("wb")
    running = []

    def run_terminal(argv, **kwargs):
        program = subprocess.Popen([python, str(script), *argv[1:]], cwd=kwargs["cwd"], stderr=log,
                                   env={**environment, **kwargs["env"]})
        running.append(program)
        key = MemberTerminalKey(kwargs["agent_id"], kwargs["member"], kwargs["role"])
        rig.host.rows = (ObservedTerminal(key, "1", TerminalEvidence.LIVE, kwargs["spec_digest"], "core",
                                          kwargs["launch_id"].hex, process_pid=program.pid),)
        return SimpleNamespace(address="1")

    monkeypatch.setattr(rig.host, "ensure_running_and_run_terminal", run_terminal)
    spec = replace(rig.spec, session_ref=str(uuid4()))
    rig.desired.upsert_harness(spec)
    _, launcher = rig.boot()
    try:
        process = launcher.start(spec)
        deadline = time.monotonic() + 30
        while not process.dispatch_ready and time.monotonic() < deadline:
            time.sleep(0.1)
        assert process.dispatch_ready, (tmp_path / "harness.log").read_text(errors="replace")[-2000:]
    finally:
        for program in running:
            program.kill()
            program.wait(10)
        log.close()
