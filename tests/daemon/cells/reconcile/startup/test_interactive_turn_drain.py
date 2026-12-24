"""Drive a real private member relay during a configuration-driven restart."""
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from tests.support.actor_hosts import module_actor_host_registry

import json
import multiprocessing
import os
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.composition.cells.reconcile import CellReconcileStartBarrier
from mobe.core.app.hooks.service import DaemonHookService, TurnObserver
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.domain.cells.reconcile import ReconcileMemberPhase
from mobe.core.edge.api.mcp.unix import UnixDaemonConnection
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.kernel import HookBus
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.startup.test_startup_adopt import (
    _World,
    _no_template_seed as _no_template_seed,
)
from tests.daemon.harnesses.interactive.claude_connector.test_production import (
    Supervisor,
)
from tests.daemon.harnesses.interactive.member_channel.test_reports import (
    CAPS,
    END,
    HANDSHAKE,
    HELLO,
    REFRESH,
    START,
)
from tests.daemon.inbox.authority.full_writer.support import authority as authority


class _TerminalHost(Supervisor):
    def __init__(self, program_pid):
        super().__init__()
        self.program_pid = program_pid

    def ensure_running_and_run_terminal(self, argv, **kwargs):
        terminal = super().ensure_running_and_run_terminal(argv, **kwargs)
        self.rows = (*self.rows[:-1], replace(self.rows[-1], process_pid=self.program_pid))
        return terminal


def _reporter(config_path, actor, session_ref):
    config = json.loads(config_path.read_bytes())["mcpServers"]["mobe"]
    args = config["args"]
    client = UnixDaemonConnection(Path(args[args.index("--member-relay") + 1]))
    identity = {
        "actor": actor,
        "member": args[args.index("--member") + 1],
        "sessionRef": session_ref,
        "producerEpoch": "reporter",
        "reportToken": config["env"]["MOBE_MEMBER_REPORT_TOKEN"],
    }

    def report(method, **fields):
        return client._request_sync(method, {**identity, **fields}, None)

    return report


@pytest.fixture
def member_launch(tmp_path_factory, authority, request):
    home = tmp_path_factory.mktemp("d")
    world = _World(
        home,
        barrier=CellReconcileStartBarrier(opened=False),
        row={"headless": False, "session_ref": str(uuid4())},
    )
    app = world.app
    app.state_dir.chmod(0o700)
    app.mobe_home.mkdir(mode=0o700, exist_ok=True)
    app.mobe_home.chmod(0o700)
    app.epoch = "daemon-a"
    app.agents.require = app.agents.get
    app._agent_session_domains = SimpleNamespace(
        agent=SimpleNamespace(resolve_workspace_path=lambda _: home)
    )
    child_reporter = getattr(request, "param", None) == "child-reporter"
    host = _TerminalHost(os.getpid() if child_reporter else os.getppid())
    app._member_terminal_supervisor = host
    bus = HookBus(actor_host=world.actor_hosts.host_for("hooks"))
    hooks = DaemonHookService(
        bus=bus,
        config_path_for_agent=lambda _: home / "hooks.json",
        consumers={},
        handler_notifier=lambda *_args, **_kw: None,
        member_turn_inbox=authority[0],
    )
    connector = MemberTerminalConnector(
        app,
        inbox=authority[0],
        supervisor_for=lambda _: host,
        observe=TurnObserver(hooks).observe_carrier_turn,
        drain_member_turns=hooks.drain_member_turns,
    )
    app._member_terminal_connector = connector
    launcher = HarnessLauncher(
        interactive_connectors={"claude": connector},
        worker_channel_factory=lambda spec: build_worker_channel(
            actor=world.worker.uri,
            session_ref=spec.session_ref,
            mobe_home=app.mobe_home,
            state_dir=app.state_dir,
        ),
    actor_host_fallback=module_actor_host_registry, python_delivery_gate=python_worker_delivery_gate, recorded_codex_versions=recorded_codex_versions)
    app.desired_state.upsert_harness(world.spec)
    world.launcher.start = launcher.start
    try:
        world.harnesses.start(world.spec)
        assert world.harnesses.wait_ready("claude", "worker", 5.0), world.logged
        world.declare_member()
        world.barrier.open()
        wait_until(
            lambda: (
                world.member_phase(ReconcileMemberPhase.READY)
                or world.member_phase(ReconcileMemberPhase.FAILED)
            )
        )
        assert world.member_phase(ReconcileMemberPhase.READY), world.member().last_error
        argv, _ = host.launches[0]
        report = _reporter(Path(argv[argv.index("--mcp-config") + 1]), world.worker.uri, world.spec.session_ref)
        yield world, host, connector, report
    finally:
        connector.close()
        bus.close()
        world.close()


def _drift(world, host):
    world.declare_member({"model": "opus"})
    revision = world.runtime.lookup(world.worker.cell_id).revision
    wait_until(lambda: world.coordinator.snapshot(world.worker.cell_id).effective_revision == revision)
    wait_until(lambda: bool(host.removed) or world.member().waiting_for_restart_turn)
    assert not host.removed, "configuration drift stopped the live launch before drain"
    assert world.member().waiting_for_restart_turn


def _restarted(world, host):
    wait_until(lambda: len(host.launches) == 2 and world.member_phase(ReconcileMemberPhase.READY))
    assert len(host.removed) == 1 and world.persisted_row().model == "opus"
    assert world.persisted_row().session_ref == world.spec.session_ref


def _refresh(report, epoch, seq, *runs, **identity):
    return report(REFRESH, **epoch, **identity, seq=seq, schemaVersion=1, capabilities=CAPS,
                  openRuns=[{"reportId": r, "phase": "executing"} for r in runs])["applied"]


def test_config_drift_waits_for_last_reported_turn_before_restarting(member_launch, monkeypatch):
    world, host, connector, report = member_launch
    epoch = {"daemonEpoch": report(HELLO, **HANDSHAKE)["daemonEpoch"]}
    assert _refresh(report, epoch, 1)
    for run in ("one", "two"):
        assert report(START, **epoch, reportId=run)["ok"]
    (process,) = connector._processes
    assert process.read_run_facts().open_count == 2
    _drift(world, host)
    last_turn_seen = Event()
    read = connector.open_turns

    def observe(*args):
        turns = read(*args)
        if turns.open_report_ids == {"two"}:
            last_turn_seen.set()
        return turns

    monkeypatch.setattr(connector, "open_turns", observe)
    report(END, **epoch, reportIds=["one"])
    assert last_turn_seen.wait(5)
    snap = world.coordinator.reconcile_cell(world.runtime.lookup(world.worker.cell_id))
    assert snap.members[0].waiting_for_restart_turn and not host.removed
    report(END, **epoch, reportIds=["two"])
    _restarted(world, host)


def test_finishing_single_admission_slot_still_waits_for_carrier(member_launch):
    world, host, _, report = member_launch
    epoch = {"daemonEpoch": report(HELLO, **HANDSHAKE)["daemonEpoch"]}
    assert _refresh(report, epoch, 1, "external")
    key = world.worker.cell_id, world.worker.uri
    assert world.member().in_flight_work_id is None and world.coordinator.can_admit_work(*key)
    assert world.coordinator.begin_work(*key, "admitted")
    assert not world.coordinator.can_admit_work(*key)
    assert not world.coordinator.begin_work(*key, "second")
    _drift(world, host)
    assert not world.coordinator.finish_work(*key, "wrong")
    assert world.coordinator.finish_work(*key, "admitted")
    assert world.member().in_flight_work_id is None and world.member().waiting_for_restart_turn
    assert not world.coordinator.can_admit_work(*key)
    assert _refresh(report, epoch, 2)
    _restarted(world, host)


def test_rebuild_requires_current_producer_refresh_and_rejects_stale_empty(member_launch):
    world, host, connector, report = member_launch
    epoch = {"daemonEpoch": report(HELLO, **HANDSHAKE)["daemonEpoch"]}
    assert _refresh(report, epoch, 4, "one")
    _drift(world, host)
    old_epoch = world.coordinator.snapshot(world.worker.cell_id).epoch
    world.coordinator.restart_cell_actor(world.worker.cell_id)
    wait_until(lambda: world.member() and world.member().waiting_for_restart_turn)
    assert world.coordinator.snapshot(world.worker.cell_id).epoch != old_epoch
    assert not _refresh(report, epoch, 3) and not _refresh(report, epoch, 4)
    newer = {"producerEpoch": "new-reporter"}
    assert report(HELLO, **HANDSHAKE, **newer)["refreshRequired"]
    def read():
        return connector.open_turns(world.worker.agent_id, "worker")

    assert not read().complete
    assert not _refresh(report, {"daemonEpoch": "old-daemon"}, 1, **newer)
    assert _refresh(report, epoch, 1, "two", **newer)
    turns = read()
    assert turns.complete and turns.open_report_ids == {"two"}
    assert turns.source_version[:2] == (world.app.epoch, "new-reporter")
    assert not _refresh(report, epoch, 1, **newer)
    assert world.member().waiting_for_restart_turn and not host.removed
    assert _refresh(report, epoch, 2, **newer)
    _restarted(world, host)


@pytest.mark.parametrize("transition", ["start", "replace-producer"])
def test_empty_set_changing_during_launch_check_defers_restart(member_launch, monkeypatch, transition):
    world, host, connector, report = member_launch
    epoch = {"daemonEpoch": report(HELLO, **HANDSHAKE)["daemonEpoch"]}
    assert _refresh(report, epoch, 1)
    (process,) = connector._processes
    current = process._current
    changed = []
    producer = {"producerEpoch": "replacement"} if transition == "replace-producer" else {}

    def change_during_check():
        if not changed:
            changed.append(True)
            if producer:
                assert report(HELLO, **HANDSHAKE, **producer)["refreshRequired"]
            else:
                assert report(START, **epoch, reportId="new-turn")["ok"]
        return current()

    monkeypatch.setattr(process, "_current", change_during_check)
    turns = connector.open_turns(world.worker.agent_id, "worker")
    assert changed and (not turns.complete or turns.open_report_ids)
    _drift(world, host)
    assert _refresh(report, epoch, 2, **producer)
    _restarted(world, host)


def test_late_empty_source_version_cannot_release_observed_work(member_launch, monkeypatch):
    world, host, connector, report = member_launch
    epoch = {"daemonEpoch": report(HELLO, **HANDSHAKE)["daemonEpoch"]}
    assert _refresh(report, epoch, 1)
    before_start = connector.open_turns(world.worker.agent_id, "worker")
    assert before_start.complete and not before_start.open_report_ids
    assert report(START, **epoch, reportId="one")["ok"]
    _drift(world, host)
    reads = []

    def delayed_read(*_args):
        reads.append(True)
        return before_start

    with monkeypatch.context() as patch:
        patch.setattr(connector, "open_turns", delayed_read)
        wait_until(lambda: bool(reads))
        snap = world.coordinator.reconcile_cell(world.runtime.lookup(world.worker.cell_id))
        assert snap.members[0].waiting_for_restart_turn and not host.removed
    report(END, **epoch, reportIds=["one"])
    _restarted(world, host)


def test_terminal_loss_releases_drift_but_missing_observation_does_not(member_launch, monkeypatch):
    world, host, connector, report = member_launch
    epoch = {"daemonEpoch": report(HELLO, **HANDSHAKE)["daemonEpoch"]}
    assert _refresh(report, epoch, 1, "abandoned")
    _drift(world, host)
    original = host.rows
    host.rows = None
    assert not connector.open_turns(world.worker.agent_id, "worker").complete
    host.rows = (replace(original[0], launch_id=uuid4().hex),)
    replacement = connector.open_turns(world.worker.agent_id, "worker")
    assert replacement.launch_id == host.rows[0].launch_id and not replacement.complete
    assert world.member().waiting_for_restart_turn and not host.removed
    monkeypatch.setattr("mobe.core.app.terminals.connector.process.unlisted_program_alive", lambda *_: False)
    host.rows = ()
    wait_until(lambda: len(host.launches) == 2 and world.member_phase(ReconcileMemberPhase.READY))
    assert world.persisted_row().model == "opus"
    assert world.persisted_row().session_ref == world.spec.session_ref


def _hold_open_report(config_path, actor, session_ref, ready, release):
    report = _reporter(config_path, actor, session_ref)
    epoch = {"daemonEpoch": report(HELLO, **HANDSHAKE)["daemonEpoch"]}
    assert _refresh(report, epoch, 1)
    assert report(START, **epoch, reportId="abandoned")["ok"]
    ready.set()
    assert release.wait(20)


@pytest.mark.parametrize("member_launch", ["child-reporter"], indirect=True)
def test_confirmed_peer_loss_releases_drift_after_unknown(member_launch, monkeypatch):
    from mobe.core.app.terminals import carrier

    world, host, _, _ = member_launch
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    argv, _ = host.launches[0]
    child = ctx.Process(target=_hold_open_report, args=(
        Path(argv[argv.index("--mcp-config") + 1]), world.worker.uri, world.spec.session_ref, ready, release,
    ))
    child.start()
    try:
        assert ready.wait(10)
        _drift(world, host)
        checks = []

        def unknown_peer(*_args):
            checks.append(True)
            return None

        with monkeypatch.context() as patch:
            patch.setattr(carrier, "_peer_has_exited", unknown_peer)
            wait_until(lambda: bool(checks))
            assert world.member().waiting_for_restart_turn and not host.removed
    finally:
        release.set()
        child.join(5)
        if child.is_alive():
            child.terminate()
            child.join(5)
    assert child.exitcode == 0
    _restarted(world, host)
