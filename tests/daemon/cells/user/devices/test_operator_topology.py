"""Device approval and delivery retry admit a local operator by this home's managed process topology.

Decisions:
  R29 forbids classifying callers by identity binding, so the shared local
  operator gate reads process topology only (coordinator 2026-12-09, #511
  semantic conflict 1).  The identity-binding case that used to live in
  ``test_device_operator.py`` is replaced by these cases.
  A peer is managed when its ancestry reaches a member terminal the connector
  holds, or the server or a holder process that this home's private hc core
  reports, matched with its birth identity.  The second rule does not depend
  on adoption, so a member terminal the connector does not hold (empty
  connector, no connector, an unadopted terminal) is still refused.
  Only this home's private core counts: an operator working in their own hc
  core is admitted, even with ``HC_SOCKET`` pointing at that core.  A private
  core socket that exists but cannot report its status fails closed.
  The process trees are real and detached from pytest, so the daemon-ancestry
  refusal cannot make an operator case pass or fail by accident; only the
  core's status reply comes from the fake hc server.
  The router reads the private-core rule through a port that the daemon
  application binds; the router does not import the application layer for it,
  and an unbound port fails closed (coordinator 2026-12-09, #511 architecture
  review).  The rule and its threat model are in
  ``docs/design/owner-device-approval-process-topology-2026-12-09.md``.
"""

import ast
import os
from pathlib import Path
import signal
import subprocess
import time
from threading import Lock

import pytest

from mobe.core.app.application.messaging.inbox_surface.recovery import _MemberDeliveryRecoveryMixin
from mobe.core.app.onboarding.lifecycle.user_cell import ensure_login_cell
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.identity import IdentityTransactionLock, read_identity_snapshot
from mobe.kernel import DaemonRequestError, hc_core_socket_path, ipc_errors, process_birth_identity, process_parent_pid
from tests.daemon.cells.user.devices.test_device_operator import Application, approve, signed
from tests.daemon.cells.user.test_login_recovery import commit
from tests.daemon.terminals.fake_hc.server import FakeHcServer

TREE = """echo $$ > "$1/holder.pid"
bash -c 'echo $$ > "$1/program.pid"; sleep 600 & echo $! > "$1/agent.pid"; wait' _ "$1" &
bash -c 'sleep 600 & echo $! > "$1/other.pid"; wait' _ "$1" &
wait
"""


class TopologyApplication(Application, _MemberDeliveryRecoveryMixin):
    pass


class _Registered:
    def __init__(self, pid):
        self.pid = pid

    def identities(self):
        return ((self.pid, process_birth_identity(self.pid)),)


def _connector(*pids):
    connector = MemberTerminalConnector.__new__(MemberTerminalConnector)
    connector._guard = Lock()
    connector._closed = False
    connector._processes = {_Registered(pid) for pid in pids}
    return connector


def _wait_for(path):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return int(path.read_text())
        time.sleep(0.02)
    raise AssertionError(f"{path.name} was not written")


def _ancestry(pid):
    seen = []
    while isinstance(pid, int) and pid > 1 and len(seen) < 64:
        seen.append(pid)
        pid = process_parent_pid(pid)
    return seen


class _Trees:
    def __init__(self, root):
        self.root = root
        self.pids = []

    def detached(self, name, script, *args):
        directory = self.root / name
        directory.mkdir()
        body = directory / "tree.sh"
        body.write_text(script)
        subprocess.run(["bash", "-c", 'bash "$0" "$@" </dev/null >/dev/null 2>&1 & exit 0', str(body), *args],
                       check=True)
        return directory

    def core(self, name):
        directory = self.detached(name, TREE, str(self.root / name))
        tree = {key: _wait_for(directory / f"{key}.pid") for key in ("holder", "program", "agent", "other")}
        server = self.detached(f"{name}-server", 'sleep 600 & echo $! > "$1/server.pid"; wait\n',
                               str(self.root / f"{name}-server"))
        tree["server"] = _wait_for(server / "server.pid")
        self.pids.extend(tree.values())
        return tree

    def outside(self):
        directory = self.detached("outside", 'sleep 600 & echo $! > "$1/outside.pid"; wait\n',
                                  str(self.root / "outside"))
        pid = _wait_for(directory / "outside.pid")
        self.pids.append(pid)
        return pid

    def close(self):
        for pid in reversed(self.pids):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def _core(socket, tree):
    holders = [{"pid": tree["holder"], "instance": "holder", "current": True, "terminals": 2}]
    return FakeHcServer(socket, holders=holders, server_pid=tree["server"])


@pytest.fixture
def topology(tmp_path, monkeypatch):
    trees = _Trees(tmp_path)
    commit(tmp_path / "o")
    app = TopologyApplication(tmp_path / "o", LocalOrgFs(author="user:alice"))
    with IdentityTransactionLock.acquire(app.mobe_home):
        ensure_login_cell(app.mobe_home, app.state_dir, read_identity_snapshot(app.mobe_home))
    socket = hc_core_socket_path(app.mobe_home)
    socket.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        private = trees.core("private")
        operator = trees.core("operator")
        outside = trees.outside()
        for pid in (private["agent"], private["other"], operator["agent"], outside):
            assert os.getpid() not in _ancestry(pid), "the process tree must not descend from the test process"
        assert private["holder"] in _ancestry(private["agent"])
        assert private["server"] not in _ancestry(private["agent"])
        operator_socket = tmp_path / "operator-hc.sock"
        with _core(socket, private) as private_core, _core(operator_socket, operator):
            monkeypatch.setenv("HC_SOCKET", str(operator_socket))
            yield app, private, operator, outside, private_core
    finally:
        trees.close()


def _gates(app, peer, connector):
    app._ipc_peer.pid = peer
    app._member_terminal_connector = connector
    outcome = {}
    try:
        app._admit_member_delivery_retry({}, "ipc")
        outcome["retry"] = "admitted"
    except DaemonRequestError as refused:
        outcome["retry"] = refused.code
    try:
        approve(app, signed(app, "active"))
        outcome["device"] = "admitted"
    except DaemonRequestError as refused:
        outcome["device"] = refused.code
    return outcome


REFUSED = {"retry": ipc_errors.CALLER_NOT_AUTHORIZED, "device": ipc_errors.CALLER_NOT_AUTHORIZED}
ADMITTED = {"retry": "admitted", "device": "admitted"}


@pytest.mark.parametrize("case", ["registered", "connector-empty", "no-connector", "unadopted"])
def test_agent_hosted_by_the_private_core_is_refused(topology, case):
    app, private, _operator, _outside, _core = topology
    connector = {"registered": _connector(private["program"]), "connector-empty": _connector(),
                 "no-connector": None, "unadopted": _connector(private["program"])}[case]
    peer = private["other"] if case == "unadopted" else private["agent"]
    assert _gates(app, peer, connector) == REFUSED
    assert app.fs.spaces() == ()


@pytest.mark.parametrize("case", ["outside-hc", "own-hc-core"])
def test_operator_outside_this_homes_private_core_is_admitted(topology, case):
    app, private, operator, outside, _core = topology
    peer = outside if case == "outside-hc" else operator["agent"]
    assert _gates(app, peer, _connector(private["program"])) == ADMITTED


def test_unreadable_private_core_status_fails_closed(topology):
    app, private, _operator, outside, core = topology
    core.server_pid = 1
    assert _gates(app, outside, _connector(private["program"])) == REFUSED
    core.close()
    socket = hc_core_socket_path(app.mobe_home)
    socket.unlink(missing_ok=True)
    socket.write_text("")
    assert _gates(app, outside, None) == REFUSED
    socket.unlink()
    assert _gates(app, outside, None) == ADMITTED


def test_unbound_topology_port_fails_closed(topology):
    app, private, _operator, outside, _core = topology
    app._private_core_hosts_peer = None
    assert _gates(app, outside, _connector(private["program"])) == REFUSED


def test_the_application_binds_the_topology_port_the_router_reads():
    from mobe.core.app.application import DaemonApplication
    from mobe.core.app.terminals import private_core_hosts_peer
    from mobe.core.edge.api.ipc import router

    assert DaemonApplication._private_core_hosts_peer is private_core_hosts_peer
    tree = ast.parse(Path(router.__file__).read_text(encoding="utf-8"))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imported |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    assert sorted(name for name in imported if name and (
        name == "mobe.core.app.interface" or name.startswith("mobe.core.app.terminals"))) == []
