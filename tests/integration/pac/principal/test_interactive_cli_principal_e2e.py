"""Real-daemon acceptance for an interactive Codex CLI workflow principal.

Launching Codex itself would require a model credential and network access. This
uses the lowest substituted carrier layer: a stored interactive session row
with Codex's production source/runtime. Everything after that row is real:
the isolated daemon process, Unix socket, CLI subprocesses, PAC fence, graph
reactor, and inbox authority.

Decision (S9-A, the legacy ``session.*`` IPC methods are deleted): the row is
no longer written by a ``session.register`` IPC frame.  The test creates the
agent through a running daemon (``agent.create``), stops it, writes the row
into the home's desired state under the agent's address, and starts the daemon
again so startup restores it, as it restores rows an older daemon persisted.
The row's cwd is its own ``workspace`` directory: startup re-saves the agent
with that cwd, and the agent's config directory may not lie inside it (the
temporary root holds the home).  The ``session.heartbeat`` call before
completion went with the method.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from mobe.core.runtime.agent.desired_state import DesiredStateStore, InteractiveSession
from tests.support.runtime.environment import assert_root_local_environment, isolated_environment


OWNER = "e2e"
NODE = "e2e-pac-principal"
SESSION = "codex-interactive-session"
OUTPUT = "interactive-principal-completion"


def _ipc(socket_path: Path, method: str, params: dict[str, Any]) -> dict[str, Any]:
    request_id = uuid4().hex
    frame = {
        "version": 1,
        "id": request_id,
        "method": method,
        "params": params,
    }
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(15)
    try:
        client.connect(str(socket_path))
        client.sendall(json.dumps(frame, separators=(",", ":")).encode() + b"\n")
        buffer = bytearray()
        while True:
            chunk = client.recv(65536)
            if not chunk:
                raise AssertionError(f"daemon closed before answering {method}")
            buffer.extend(chunk)
            while b"\n" in buffer:
                line, _, remainder = buffer.partition(b"\n")
                buffer = bytearray(remainder)
                if not line:
                    continue
                response = json.loads(line)
                if response.get("id") != request_id:
                    continue
                assert "error" not in response, response
                result = response.get("result")
                assert isinstance(result, dict), response
                return result
    finally:
        client.close()


def _cli(env: dict[str, str], *arguments: str) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, "-m", "mobe.cli", *arguments, "--json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, (
        f"command {arguments!r} failed\nstdout={completed.stdout}\n"
        f"stderr={completed.stderr}"
    )
    result = json.loads(completed.stdout)
    assert isinstance(result, dict) and result.get("ok") is True, result
    return result


def _wait_for(predicate: Any, *, timeout: float = 20) -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except (ConnectionError, OSError, AssertionError, json.JSONDecodeError):
            pass
        time.sleep(0.05)
    raise AssertionError(f"condition did not become true; last={last!r}")


def _start_daemon(environment: dict[str, str], daemon_log: Path) -> subprocess.Popen[str]:
    with daemon_log.open("a", encoding="utf-8") as log:
        return subprocess.Popen(
            [sys.executable, "-m", "mobe.cli", "daemon", "run", "--json"],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
        )


def _stop_daemon(daemon: subprocess.Popen[str]) -> None:
    if daemon.poll() is None:
        os.kill(daemon.pid, signal.SIGTERM)
    try:
        daemon.wait(timeout=15)
    except subprocess.TimeoutExpired:
        os.kill(daemon.pid, signal.SIGKILL)
        daemon.wait(timeout=5)


def _store_interactive_row(state: Path, address: str, cwd: Path) -> None:
    """Persist the Codex interactive row the daemon restores at startup."""

    DesiredStateStore(state / "desired-state.json").register_interactive(
        InteractiveSession(
            actor=address,
            cwd=str(cwd),
            command=("codex", "app-server"),
            source="codex-app-server",
            session_ref=SESSION,
            runtime="codex_interactive",
            channel_confirmed=True,
        )
    )


def test_interactive_codex_cli_workflow_notice_stays_with_agent() -> None:
    temp_base = "/private/tmp" if Path("/private/tmp").is_dir() else "/tmp"
    with tempfile.TemporaryDirectory(prefix="mobe-pac-principal-", dir=temp_base) as raw:
        root = Path(raw)
        home = root / "home"
        mobe_home = root / "mobe"
        state = root / "state"
        workspace = root / "workspace"
        for directory in (home, mobe_home, state, workspace):
            directory.mkdir(mode=0o700)
        socket_path = state / "daemon.sock"
        daemon_log = root / "daemon.log"
        environment = isolated_environment(root)
        environment.update(
            {
                "HOME": str(home),
                "MOBE_HOME": str(mobe_home),
                "HARNESS_STATE_DIR": str(state),
                "HARNESS_SOCKET_PATH": str(socket_path),
                "MOBE_OWNER": OWNER,
                "MOBE_NODE_ID": NODE,
                "MOBE_NETWORK_ISOLATED": "1",
                "MOBE_ZENOH_LISTEN": "",
                "MOBE_ZENOH_CONNECT": "",
                "MOBE_PEER_DISCOVERY": "0",
                "NO_PROXY": "localhost,127.0.0.1",
                "no_proxy": "localhost,127.0.0.1",
            }
        )
        assert_root_local_environment(root, environment)
        try:
            _cli(environment, "init", "--no-service")
        finally:
            _cli(environment, "daemon", "stop")
        daemon_log.write_text("", encoding="utf-8")
        daemon = _start_daemon(environment, daemon_log)
        try:
            _wait_for(socket_path.exists)
            _cli(environment, "daemon", "status")
            created = _ipc(socket_path, "agent.create", {"name": "codex-interactive"})
            address = created["agent"]["uri"]
            _stop_daemon(daemon)
            _store_interactive_row(state, address, workspace)
            daemon = _start_daemon(environment, daemon_log)
            record = _wait_for(
                lambda: _ipc(socket_path, "agent.get", {"name": "codex-interactive"})
            )["agent"]
            assert record["uri"] == address
            assert address == f"agent:{OWNER}:{NODE}:{record['agentId']}"

            binding_file = root / "codex-session.ref"
            binding_file.write_text(SESSION, encoding="utf-8")
            binding_file.chmod(0o600)
            agent_environment = {
                **environment,
                "MOBE_AGENT_SESSION": "1",
                "MOBE_WORKER_ACTOR": address,
                "MOBE_WORKER_SESSION_REF_FILE": str(binding_file),
            }
            workflow = root / "workflow.yaml"
            workflow.write_text(
                "version: 2\n"
                "name: interactive-principal-e2e\n"
                "nodes:\n"
                "  - id: work\n"
                "    role: review\n"
                f"    owner: '{address}'\n"
                "    task: Complete this isolated acceptance node.\n",
                encoding="utf-8",
            )

            started = _cli(
                agent_environment,
                "workflow",
                "run",
                str(workflow),
                "--yes",
            )
            assert started["actingPrincipal"] == address
            graph_id = started["graphId"]

            def requested() -> dict[str, Any] | None:
                status = _cli(environment, "workflow", "inspect", graph_id, "--node", "work")
                node = status.get("node")
                return node if isinstance(node, dict) and node.get("requestId") else None

            node = _wait_for(requested)
            completed = _cli(
                agent_environment,
                "workflow",
                "complete",
                graph_id,
                "work",
                "--request-id",
                node["requestId"],
                "--reason-ref",
                "output:work",
                "--output-text",
                OUTPUT,
            )
            assert completed["actingPrincipal"] == address

            def completion_entry() -> dict[str, Any] | None:
                queried = _ipc(
                    socket_path,
                    "message.query",
                    {"from": address, "view": "inbox"},
                )
                return next(
                    (
                        entry
                        for entry in queried.get("entries", [])
                        if OUTPUT in str(entry)
                    ),
                    None,
                )

            notice = _wait_for(completion_entry)
            fetched = _ipc(
                socket_path,
                "message.pending.list",
                {"from": address, "sessionRef": SESSION, "fetched": True},
            )
            assert notice["messageId"] in {
                item["messageId"] for item in fetched["messages"]
            }
            # ``user:`` notifications bypass the durable inbox and go to the
            # owner's squire.  The PAC notification journal is the authority
            # that can prove this completion was never addressed to that path.
            database = state / "pac-graph.sqlite3"
            with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
                recipients = {
                    row[0]
                    for row in db.execute(
                        "SELECT recipient FROM notifications "
                        "WHERE instr(text, ?) > 0",
                        (OUTPUT,),
                    )
                }
            assert address in recipients
            assert f"user:{OWNER}" not in recipients
        except BaseException:
            if daemon_log.exists():
                print(daemon_log.read_text(encoding="utf-8")[-12000:])
            raise
        finally:
            _stop_daemon(daemon)
