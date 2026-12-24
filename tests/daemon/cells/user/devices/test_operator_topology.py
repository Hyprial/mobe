"""Device approval and delivery retry admit every local process of this user.

Decisions:
  #1637 (d-agent-acts-as-user) replaces the process topology gate of
  2026-12-09: a request over this home's local IPC socket is the operator's,
  wherever the process sits.  Only another origin is refused.
  The process trees are real and detached from pytest, and this home's private
  hc core reports the holder that hosts the agent, so the cases are the ones
  the old gate refused; a gate that read the topology again would fail here.
"""

from mobe.core.app.actor_custody import ActorHostCustody
import os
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
from mobe.kernel import DaemonRequestError, hc_core_root, hc_core_socket_path, ipc_errors, process_birth_identity, process_parent_pid
from tests.support.actor_hosts import module_actor_host_registry
from tests.daemon.cells.user.devices.test_device_operator import Application, approve, signed
from tests.daemon.cells.user.test_login_recovery import commit
from tests.daemon.terminals.fake_hc.server import FakeHcServer, fake_hc_endpoint, make_fake_hc_unreachable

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
    hc_core_root(app.mobe_home).mkdir(mode=0o700, parents=True, exist_ok=True)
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
        operator_socket = fake_hc_endpoint(tmp_path / "operator-hc.sock")
        with _core(socket, private), _core(operator_socket, operator):
            monkeypatch.setenv("HC_SOCKET", str(operator_socket))
            yield app, private, operator, outside
    finally:
        trees.close()


def _gates(app, peer, connector, origin="ipc"):
    app._ipc_peer.pid = peer
    app._member_terminal_connector = connector
    outcome = {}
    try:
        app.admit_member_delivery_retry({}, origin)
        outcome["retry"] = "admitted"
    except DaemonRequestError as refused:
        outcome["retry"] = refused.code
    try:
        approve(app, signed(app, "active"), origin=origin)
        outcome["device"] = "admitted"
    except DaemonRequestError as refused:
        outcome["device"] = refused.code
    return outcome


REFUSED = {"retry": ipc_errors.LOCAL_OPERATOR_REQUIRED, "device": ipc_errors.LOCAL_OPERATOR_REQUIRED}
ADMITTED = {"retry": "admitted", "device": "admitted"}


@pytest.mark.parametrize("case", ["registered", "connector-empty", "no-connector", "unadopted"])
def test_agent_hosted_by_the_private_core_is_admitted(topology, case):
    app, private, _operator, _outside = topology
    connector = {"registered": _connector(private["program"]), "connector-empty": _connector(),
                 "no-connector": None, "unadopted": _connector(private["program"])}[case]
    peer = private["other"] if case == "unadopted" else private["agent"]
    assert _gates(app, peer, connector) == ADMITTED


@pytest.mark.parametrize("case", ["outside-hc", "own-hc-core", "daemon-child", "unreadable"])
def test_every_other_local_process_is_admitted(topology, case):
    app, private, operator, outside = topology
    peer = {"outside-hc": outside, "own-hc-core": operator["agent"], "daemon-child": os.getpid(), "unreadable": None}[case]
    assert _gates(app, peer, _connector(private["program"])) == ADMITTED


@pytest.mark.parametrize("origin", ["worker", "mobile", "http", None])
def test_another_origin_is_refused_whatever_the_peer(topology, origin):
    app, private, _operator, outside = topology
    for peer in (private["agent"], outside, None):
        assert _gates(app, peer, None, origin) == REFUSED
    assert app.fs.spaces() == ()


def test_an_unreachable_private_core_does_not_change_admission(topology):
    app, _private, _operator, outside = topology
    make_fake_hc_unreachable(hc_core_socket_path(app.mobe_home))
    assert _gates(app, outside, None) == ADMITTED
