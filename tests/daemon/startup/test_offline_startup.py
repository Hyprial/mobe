"""A daemon started without a network becomes ready, stays, and connects later (#2766).

The daemon cases run the whole application with the sidecar fixture, which
refuses ``up`` while the marker file exists. The replay cases use real receipts
and a real directory store; only the supervisor and the sidecar are doubles.
"""

from __future__ import annotations

import io
import json
import shutil
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.cli.commands.daemon import commands as daemon_commands
from mobe.cli.output import CliResult, emit_result
from mobe.core.app.application import DaemonApplication
from mobe.core.app.composition.tailnet.startup import start_before_transport
from mobe.core.app.configuration.impl.forwarding_config import AutomaticForwarding, automatic_forwarding
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.edge.services.tailnet import receipt_path
from mobe.core.runtime.ports import AllLocal
from tests.daemon.forwarding.auto.test_forwarding_auto import _device_home
from tests.daemon.forwarding.launch_home import direct_sidecar_home
from tests.daemon.forwarding.membership.hardening.support import (
    LOCAL_DEVICE,
    OWNER,
    LegacyHome,
    legacy_row,
)
from tests.daemon.ipc.contracts.maintenance.ps.test_ps_consumers import _stub_cli_services

FIXTURE = Path(__file__).resolve().parents[3] / "tests/fixtures/network/fake_forwarding_sidecar.py"
LISTEN = ("unixsock-stream//tmp/hr-offline-zenoh.sock",)
TAILNET = "joined-organization"


@pytest.fixture
def root() -> Iterator[Path]:
    with TemporaryDirectory(prefix="hrpy-off-", dir="/tmp") as directory:
        yield Path(directory)


def _until(what: str, check: Callable[[], bool], seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, f"never happened: {what}"
        time.sleep(0.05)


class _Offline:
    """One home and its application; ``offline`` is the network switch."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
        self.offline = root / "offline"
        self.offline.touch()
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.failure: BaseException | None = None
        home = direct_sidecar_home(root)
        wrapper = root / "mobe-tailcat"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FIXTURE}" "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)
        if kind != "never-signed-in":
            _device_home(home)
        if kind == "joined":
            self._join(root, home, monkeypatch)
        for key, value in {
            "FAKE_FORWARD_RECEIPT": str(root / "receipt.jsonl"),
            "FAKE_FORWARD_OFFLINE": str(self.offline),
            "MOBE_PEER_DISCOVERY": "0",
            "MOBE_SERVICE_AUTOINSTALL": "0",
            "MOBE_ZENOH_SLOT_POOL": "2",
            "MOBE_TAILCAT_BINARY": str(wrapper),
        }.items():
            monkeypatch.setenv(key, value)
        for key in ("MOBE_FORWARDING_COMMAND", "MOBE_FORWARDING_UP", "MOBE_FORWARDING", "MOBE_NETWORK_ISOLATED"):
            monkeypatch.delenv(key, raising=False)
        automatic, reason = automatic_forwarding(home, {"MOBE_TAILCAT_BINARY": str(wrapper)}, node_id="node-a")
        assert isinstance(automatic, AutomaticForwarding) is (kind != "never-signed-in")
        state = home / "state"
        state.mkdir(exist_ok=True, mode=0o700)
        self.app = DaemonApplication(
            state_dir=state, socket_path=state / "daemon.sock", node_id="node-a",
            mobe_home=home, owner="tester",
            forwarding_automatic=automatic, forwarding_unavailable=reason,
            **daemon_dependencies(),
        )
        write = self.app._log

        def observe(level: str, component: str, event: str, **fields: Any) -> None:
            self.events.append((event, fields))
            write(level, component, event, **fields)

        monkeypatch.setattr(self.app, "_log", observe)
        self.thread: threading.Thread | None = None

    @staticmethod
    def _join(root: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        roster = root / "roster.json"
        roster.write_text(json.dumps({
            "tailnetId": TAILNET, "serverPublic": "nodekey:server",
            "members": [{"deviceId": "node-a.example", "owner": "tester",
                         "masterPublic": "nodekey:client", "serverPublic": "nodekey:server"}],
        }), encoding="utf-8")
        monkeypatch.setenv("FAKE_FORWARD_ROSTER", str(roster))
        receipt = receipt_path(home, TAILNET)
        (home / "tailnet").mkdir(mode=0o700, exist_ok=True)
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps({
            "state": "complete", "diagnostics": {},
            "params": {"tailnetId": TAILNET, "authority": {"deviceId": "node-a.example"}},
        }), encoding="utf-8")

    def _run(self) -> None:
        try:
            self.app.run()
        except BaseException as error:  # noqa: BLE001 - reported by the waiting test
            self.failure = error

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        _until("the daemon is ready or gone", lambda: self.failure is not None or self.count("daemon.ready") > 0)
        assert self.failure is None, f"the daemon exited: {self.failure!r}"

    def forwarding(self) -> dict[str, Any]:
        return self.app.handle("ps", {})["forwarding"]

    def cli_status(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        """What ``mobe daemon status`` answers, over this daemon's own ``ps``."""

        shown: list[dict[str, Any]] = []
        services = _stub_cli_services(lambda method, **_kwargs: self.app.handle(method, {}), captured=shown)
        monkeypatch.setattr(daemon_commands, "get_services", lambda: services)
        daemon_commands.daemon_status(json_output=True)
        return shown[0]

    def ups(self) -> int:
        lines = (self.app.mobe_home.parent / "receipt.jsonl").read_text(encoding="utf-8").splitlines()
        return sum(json.loads(line)["op"] == "up" for line in lines)

    def count(self, event: str) -> int:
        return [name for name, _fields in self.events].count(event)

    def stop(self) -> None:
        if self.thread is None:
            self.app._close()
            return
        self.app.stop_event.set()
        self.thread.join(timeout=20.0)
        assert not self.thread.is_alive(), "the daemon outlived its stop"


@pytest.fixture
def offline(root: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], _Offline]]:
    built: list[_Offline] = []

    def build(kind: str) -> _Offline:
        built.append(_Offline(root, monkeypatch, kind))
        return built[-1]

    yield build
    for item in built:
        item.stop()


@pytest.mark.parametrize("kind", ["joined", "signed-in"])
def test_offline_daemon_is_ready_and_connects_without_a_restart(offline, monkeypatch, kind) -> None:
    daemon = offline(kind)
    daemon.start()
    status = daemon.forwarding()
    assert status["state"] == "waiting-network"
    assert "正在等网络" in status["detail"]
    shown = daemon.cli_status(monkeypatch)
    assert shown["network"] == {"state": "waiting", "detail": status["detail"]}
    for as_json in (True, False):
        printed = io.StringIO()
        with redirect_stdout(printed):
            emit_result(CliResult(shown), json_output=as_json)
        text = "".join(printed.getvalue().split())
        assert "relay.example" in text and "正在等网络" in text
    assert daemon.app.handle("daemon.status", {})["network"] == "waiting"

    monkeypatch.setattr("mobe.core.edge.services.forwarding.relaunch.NETWORK_WAIT_FIRST_SECONDS", 0.05)
    _until("a fifth try", lambda: daemon.ups() >= 5)
    assert daemon.failure is None
    assert daemon.forwarding()["state"] == "waiting-network"
    assert daemon.count("zenoh.forwarding.waiting_network") == 1
    assert daemon.count("org.invite_roster_unavailable") == 0

    daemon.offline.unlink()
    _until("the sidecar runs", lambda: daemon.forwarding()["state"] == "running")
    _until("the replay finished", lambda: daemon.count("membership.startup_replay.completed") == 1)
    time.sleep(2.5)
    assert daemon.count("membership.startup_replay.completed") == 1
    assert "network" not in daemon.app.handle("daemon.status", {})
    assert "network" not in daemon.cli_status(monkeypatch)
    snapshot = daemon.app._tailnet_service.status(AllLocal())
    assert snapshot.source != "unavailable"
    assert (snapshot.tailnet(TAILNET) is not None) is (kind == "joined")
    assert daemon.failure is None


def test_a_home_that_never_signed_in_is_ready_and_waits_for_nothing(offline) -> None:
    daemon = offline("never-signed-in")
    daemon.start()
    assert daemon.forwarding()["state"] == "off"
    assert "detail" not in daemon.forwarding()
    assert "network" not in daemon.app.handle("daemon.status", {})


class _InterruptedFirstLogin:
    """A first login cut off before its default organization was found.

    The account record, the receipts, their recovery, the threads and the sidecar
    process are real. The registry answers only while the network switch is on, and
    ``search`` stands for what the lifecycle does with the answer.
    """

    def __init__(self, daemon: _Offline, monkeypatch: pytest.MonkeyPatch) -> None:
        from mobe.core.app.daemon_wiring.onboarding.org_registry import OrgRegistryLifecycle
        from mobe.core.app.onboarding.operations import OperationService
        from mobe.identity import OrgRegistryUnavailable
        from mobe.kernel import atomic_json_write
        from tests.daemon.onboarding.application.test_serving_recovery import ISSUER, _bootstrap

        app, owner = daemon.app, "tester"
        settings = app.mobe_home / "settings.json"
        current = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
        atomic_json_write(settings, {
            **current, "owner": owner, "identityMode": "oidc", "identityIssuer": ISSUER, "userId": "test-sub",
        })
        journal = OperationService.open(app.state_dir / "onboarding")
        control = _bootstrap(owner)
        login = journal.begin_auth(control, "login", "first-login-test", "op-first-login")
        journal.mark_authenticated(control, login.operation_id, owner)
        receipt = journal.accept_initialize(
            control, "first-login-initialize-" + "a" * 32, "op-initialize", "receipt-initialize",
            promotion=lambda _record: None,
        )
        journal.mark_initialize(control, receipt.operation_id, "unknown")
        monkeypatch.setattr(OperationService, "open", lambda _root: journal)
        app.user_issuer = ISSUER
        self.asked = self.found = 0
        principal = SimpleNamespace(owner=owner, generation=1)
        admission = SimpleNamespace(app=app, principal=lambda: principal)
        self.lifecycle = admission.registry_lifecycle = OrgRegistryLifecycle(admission)

        def claim() -> object:
            self.asked += 1
            if daemon.offline.exists():
                raise OrgRegistryUnavailable("network-unreachable")
            return object()

        def search(_registry: object, **_kwargs: Any) -> None:
            self.found += 1

        admission.org_registry_claim = claim
        self.lifecycle._discover = search
        app.org_request_admission = admission


def test_an_interrupted_first_login_finds_its_organization_when_the_network_returns(offline, monkeypatch) -> None:
    daemon = offline("signed-in")
    login = _InterruptedFirstLogin(daemon, monkeypatch)
    daemon.start()
    _until("the first search failed", lambda: daemon.count("org.discovery.failed") == 1)
    assert daemon.forwarding()["state"] == "waiting-network"
    time.sleep(2.5)
    assert (login.asked, login.found) == (1, 0)

    daemon.offline.unlink()
    _until("the organization is found", lambda: daemon.count("org.discovery.recovered") == 1)
    assert daemon.count("zenoh.forwarding.network_back") == 1
    time.sleep(2.5)
    assert (login.asked, login.found) == (2, 1)
    assert daemon.count("daemon.ready") == 1
    assert daemon.failure is None


def test_stopping_during_the_search_ends_it(offline, monkeypatch) -> None:
    daemon = offline("signed-in")
    login = _InterruptedFirstLogin(daemon, monkeypatch)
    searching = threading.Event()

    def search(_registry: object, *, bound_principal: object, **_kwargs: Any) -> None:
        searching.set()
        assert daemon.app.stop_event.wait(30.0)
        login.lifecycle.require_current(bound_principal)
        login.found += 1

    login.lifecycle._discover = search
    daemon.start()
    _until("the first search failed", lambda: daemon.count("org.discovery.failed") == 1)
    daemon.offline.unlink()
    assert searching.wait(30.0)
    _until("the search belongs to the daemon", lambda: daemon.app._restore_thread.name == "org-discovery-retry")
    worker = daemon.app._restore_thread
    daemon.stop()
    assert not worker.is_alive()
    assert (login.asked, login.found) == (2, 0)
    assert daemon.failure is None


def test_two_local_agents_exchange_messages_while_offline(offline, monkeypatch, root) -> None:
    from mobe.core.app.composition.cells import cell_runtime
    from mobe.core.app.terminals.connector import MemberTerminalConnector
    from mobe.kernel import HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process
    from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix
    from tests.support.members.model_binding import Provider, bind_launch
    from tests.support.runtime.environment import UNIT_USER_ID

    daemon = offline("signed-in")
    app = daemon.app
    channels: dict[str, Any] = {}

    class Process(_Process):
        def __init__(self, spec: Any, *, worker_channel: Any, **_kwargs: Any) -> None:
            super().__init__()
            self.worker_channel = channels[spec.name] = worker_channel

    monkeypatch.setattr(MemberTerminalConnector, "__call__", lambda _connector, spec, channel, *_launch: Process(spec, worker_channel=channel))
    monkeypatch.setattr(shutil, "which", lambda name: str(root / name))
    app.user_id = UNIT_USER_ID
    app.model_provider = Provider()
    app._start_runtime()
    assert cell_runtime(app) is not None
    assert app._forwarding_status_json()["state"] == "waiting-network"
    source, work = root / "source", root / "work"
    source.mkdir()
    work.mkdir()
    names = []
    for name in ("alice", "bob"):
        agent = app.agents.create(
            name, config={"sources": [{"path": str(source), "required": True}], "discovery": "explicit-only"},
        )
        bind_launch(app, HarnessLaunchSpec("pi", agent.actor, False))
        answer = _wire_af_unix(app, "agent.start", {
            "name": agent.actor, "harness": "pi", "cwd": str(work), "approve": True,
        })
        assert answer.get("result", {}).get("running") is True, answer
        names.append(agent.actor)
    alice, bob = (channels[name] for name in names)
    for sender, recipient in ((alice, bob), (bob, alice)):
        answer = _wire_af_unix(app, "message.send", {
            "from": sender.actor, "sessionRef": sender.session_ref,
            "to": [recipient.actor], "message": "hello", "summary": "hello",
        })
        [delivery] = answer["result"]["deliveries"]
        assert delivery["accepted"] is True, answer


class _Supervisor:
    """Refuses membership requests until ``sidecar`` may answer them."""

    last_membership_observation = None

    def __init__(self, sidecar: Any, state: str) -> None:
        self.sidecar, self.state = sidecar, state

    def endpoints(self) -> object | None:
        return self if self.state == "running" else None

    def membership_request(self, op: str, params: dict) -> dict:
        if self.state != "running":
            raise ForwardingSidecarError("forwarding sidecar is not running", code="AUTHORITY_UNREACHABLE")
        return self.sidecar.membership_request(op, params)


@pytest.fixture
def importing(tmp_path: Path) -> Iterator[tuple[LegacyHome, str]]:
    node = LegacyHome(tmp_path)
    space = node.seed_org("group-one", [legacy_row(OWNER, LOCAL_DEVICE)])
    yield node, space
    node.close()


def _imports(node: LegacyHome) -> int:
    return [op for op, _params in node.sidecar.calls].count("membership-init")


def test_the_startup_import_runs_once_after_the_first_install(importing) -> None:
    node, space = importing
    app = node.app()
    app._forwarding_supervisor = _Supervisor(node.sidecar, "waiting-network")
    start_before_transport(app, listen=LISTEN, connect=())

    from mobe.core.app.composition.tailnet import replay_owed_receipts

    replay_owed_receipts(app)
    assert node.sidecar.calls == []
    app._forwarding_supervisor.state = "running"
    for _ in range(3):
        replay_owed_receipts(app)
    assert _imports(node) == 1
    assert json.loads(receipt_path(node.home, space).read_text())["state"] == "complete"
    assert [event for _level, event, _fields in node.events].count("membership.startup_replay.completed") == 1


def test_a_failed_replay_is_logged_once_and_tried_again(importing, monkeypatch) -> None:
    from mobe.core.app.composition.tailnet import replay_owed_receipts, startup

    node, _space = importing
    app = node.app()
    app._forwarding_supervisor = _Supervisor(node.sidecar, "waiting-network")
    start_before_transport(app, listen=LISTEN, connect=())
    now = [1000.0]
    monkeypatch.setattr(startup, "time", type("Clock", (), {"monotonic": staticmethod(lambda: now[0])}))
    app._forwarding_supervisor.state = "running"
    answer = node.sidecar.membership_request
    calls: list[str] = []

    def refuse(op: str, _params: dict) -> dict:
        calls.append(op)
        raise ForwardingSidecarError("lost again", code="AUTHORITY_UNREACHABLE")

    monkeypatch.setattr(node.sidecar, "membership_request", refuse)
    replay_owed_receipts(app)
    replay_owed_receipts(app)
    now[0] += 31.0
    replay_owed_receipts(app)
    assert len(calls) == 2
    assert [event for _level, event, _fields in node.events].count("membership.startup_replay.failed") == 1

    monkeypatch.setattr(node.sidecar, "membership_request", answer)
    now[0] += 31.0
    replay_owed_receipts(app)
    assert _imports(node) == 1


def test_an_unavailable_membership_service_keeps_the_replay_owed(importing, monkeypatch) -> None:
    from mobe.core.app.composition.tailnet import replay_owed_receipts, startup

    node, space = importing
    app = node.app()
    app._forwarding_supervisor = _Supervisor(node.sidecar, "waiting-network")
    start_before_transport(app, listen=LISTEN, connect=())
    now = [1000.0]
    monkeypatch.setattr(startup, "time", type("Clock", (), {"monotonic": staticmethod(lambda: now[0])}))
    app._forwarding_supervisor.state = "running"
    rpc = app._tailnet_service._rpc
    available = rpc.available
    monkeypatch.setattr(rpc, "available", lambda: False)
    replay_owed_receipts(app)
    names = [event for _level, event, _fields in node.events]
    assert "membership.startup_replay.completed" not in names
    assert names.count("membership.startup_replay.failed") == 1

    monkeypatch.setattr(rpc, "available", available)
    replay_owed_receipts(app)
    assert _imports(node) == 0
    now[0] += 31.0
    replay_owed_receipts(app)
    assert _imports(node) == 1
    assert json.loads(receipt_path(node.home, space).read_text())["state"] == "complete"


def test_a_broken_sidecar_still_fails_the_start(importing) -> None:
    node, _space = importing
    app = node.app()
    app._forwarding_supervisor = _Supervisor(node.sidecar, "restarting")
    with pytest.raises(ForwardingSidecarError) as failure:
        start_before_transport(app, listen=LISTEN, connect=())
    assert failure.value.code == "AUTHORITY_UNREACHABLE"
