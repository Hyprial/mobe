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
  core's status reply comes from the fake hc server. An orphan with an
  unreadable parent must be refused. For the complete-ancestry control in
  that case only, model the detached root's parent as init. All intervening
  processes, ownership, birth markers and the status channel remain real.
  The router reads the private-core rule through a port that the daemon
  application binds; the router does not import the application layer for it,
  and an unbound port fails closed (coordinator 2026-12-09, #511 architecture
  review).  The rule and its threat model are in
  ``docs/design/owner-device-approval-process-topology-2026-12-09.md``.
"""

from mobe.core.app.actor_custody import ActorHostCustody
import ast
import os
from pathlib import Path
import sys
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
from tests.support.actor_hosts import module_actor_host_registry
from tests.daemon.cells.user.devices.test_device_operator import Application, approve, signed
from tests.daemon.cells.user.test_login_recovery import commit
from tests.daemon.terminals.fake_hc.server import FakeHcServer

TREE = """
import os
from pathlib import Path
import subprocess
import sys
import time

root = Path(__file__).parent
role = sys.argv[1]
children = {
    "root": ["private-holder", "operator-holder", "private-server", "operator-server", "outside"],
    "private-holder": ["private-program", "private-other"],
    "operator-holder": ["operator-program", "operator-other"],
    "private-program": ["private-agent"],
    "operator-program": ["operator-agent"],
}


def launch(name):
    return subprocess.Popen(
        [sys.executable, "-I", "-S", __file__, name],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


if role == "detach":
    launch("root")
else:
    processes = []
    try:
        for child in children.get(role, ()):
            processes.append(launch(child))
        marker = root / (role + ".pid")
        temp = marker.with_suffix(".tmp")
        temp.write_text(str(os.getpid()))
        temp.replace(marker)
        deadline = time.monotonic() + 90
        while not (root / "stop").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        for child in processes:
            if child.wait(timeout=10) != 0:
                raise RuntimeError("topology child failed")
        if role == "root":
            (root / "done").write_text("1")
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
        script = root / "tree.py"
        script.write_text(TREE, encoding="utf-8")
        interpreter = getattr(sys, "_base_executable", None) or sys.executable
        subprocess.run([interpreter, "-I", "-S", str(script), "detach"], check=True, timeout=10)

    def core(self, name):
        return {
            key: _wait_for(self.root / f"{name}-{key}.pid")
            for key in ("holder", "program", "agent", "other", "server")
        }

    def close(self):
        (self.root / "stop").touch()
        _wait_for(self.root / "done")


def _root_parent(monkeypatch, root, parent):
    from mobe.core.app.terminals import connector, topology
    from mobe.core.edge.api.ipc import router

    def read_parent(pid):
        return parent if pid == root else process_parent_pid(pid)

    for module in (connector, topology, router):
        monkeypatch.setattr(module, "process_parent_pid", read_parent)


def _core(socket, tree):
    holders = [{"pid": tree["holder"], "instance": "holder", "current": True, "terminals": 2}]
    return FakeHcServer(socket, holders=holders, server_pid=tree["server"])


@pytest.fixture
def topology(tmp_path, monkeypatch):
    commit(tmp_path / "o")
    app = TopologyApplication(tmp_path / "o", LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    with IdentityTransactionLock.acquire(app.mobe_home):
        ensure_login_cell(app.mobe_home, app.state_dir, read_identity_snapshot(app.mobe_home))
    socket = hc_core_socket_path(app.mobe_home)
    socket.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    trees = _Trees(tmp_path)
    try:
        private = trees.core("private")
        operator = trees.core("operator")
        outside = _wait_for(tmp_path / "outside.pid")
        root = _wait_for(tmp_path / "root.pid")
        for pid in (private["agent"], private["other"], operator["agent"], outside):
            assert root in _ancestry(pid)
            assert os.getpid() not in _ancestry(pid), "the process tree must not descend from the test process"
        assert private["holder"] in _ancestry(private["agent"])
        assert private["server"] not in _ancestry(private["agent"])
        operator_socket = tmp_path / "operator-hc.sock"
        with _core(socket, private) as private_core, _core(operator_socket, operator):
            monkeypatch.setenv("HC_SOCKET", str(operator_socket))
            if process_parent_pid(root) is None:
                assert _gates(app, outside, None) == REFUSED
                _root_parent(monkeypatch, root, 1)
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


REFUSED = {"retry": ipc_errors.LOCAL_OPERATOR_REQUIRED, "device": ipc_errors.LOCAL_OPERATOR_REQUIRED}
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


def test_unreadable_detached_root_fails_closed(topology, monkeypatch, tmp_path):
    app, _private, _operator, outside, _core = topology
    _root_parent(monkeypatch, _wait_for(tmp_path / "root.pid"), None)
    assert _gates(app, outside, None) == REFUSED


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
