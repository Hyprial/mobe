"""An old background program that outlived its daemon and the new program of the same Agent never run together.

The old program is a real child process. ``orphan-processes.json`` and the saved row name it the way 0.5.6 wrote them,
so the new daemon can check and end exactly that process. Whether it is alive is asked of the system, by process id and
birth marker, at the moment the new program is launched. The new program and the terminal host are stand-ins.

``message`` and ``start`` run before the first maintenance round of the new daemon. ``restore`` is the start of a saved
Agent that still runs without a terminal. Each has a control where the old program has already ended.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.composition import AgentIdentityProjectionView, CorrelatedDomainEvents, HarnessPortClient
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
from mobe.core.app.terminals import members
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.members import start_ended_member
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, scoped_process_birth_marker
from tests.daemon.harnesses.actors.authority.support import _wait_for
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.daemon.lifecycle.restart.test_lifecycle_restart_compensation import _Process
from tests.identity.agents.registry.entity.support import (
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
    application,
)
from tests.support.actor_hosts import module_actor_host_registry


class OldProgram:
    def __init__(self) -> None:
        self.process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
        self.pid = self.process.pid
        self.marker = scoped_process_birth_marker(self.pid)
        assert self.marker
        self.recorded: str | None = self.marker

    def alive(self) -> bool:
        return self.process.poll() is None and scoped_process_birth_marker(self.pid) == self.marker

    def end(self) -> None:
        if self.alive():
            self.process.kill()
        self.process.wait(10)


class Launches(list):
    def __init__(self, old: OldProgram) -> None:
        self.old, self.old_was_alive = old, []

    def append(self, item: object) -> None:
        self.old_was_alive.append(self.old.alive())
        super().append(item)


def _old_home(home: Path, harness: str, old: OldProgram) -> None:
    before = application(home)
    before.agents.create("worker", preferred_harness=harness)
    before.desired_state.upsert_harness(HarnessLaunchSpec(harness, "worker", member="worker"))
    before.desired_state.remove_harness(harness, "worker", "worker")
    _TEST_APPLICATIONS.remove(before)
    before._close()
    before._close_home_lease()
    with closing(sqlite3.connect(home / "lifecycle-operations.sqlite3")) as db, db:
        db.execute(
            "INSERT INTO harnesses(harness, name, member, headless, args_json, ownership, cwd, command_json, status) "
            "VALUES(?, 'worker', 'worker', 1, '[]', 'managed', ?, ?, 'running')",
            (harness, str(home.parent), json.dumps([f"/usr/bin/{harness}"])))
    (home / "orphan-processes.json").write_text(json.dumps({
        "schema": "mobe.orphan-processes/v1", "journal_seq": 0, "orphans": [{
            "orphan_id": f"{harness}:worker:{old.pid}:{old.recorded}" if old.recorded else f"{harness}:worker:unidentified",
            "harness_id": f"{harness}:worker",
            "pid": old.pid, "marker": old.recorded, "observed": True, "first_seen_ms": 1, "owner_id": "old-daemon",
            "orphan_since_ms": None, "last_probe_ms": None, "gc_attempts": 0, "state": "alive", "detail": None,
            "unknown_since_ms": None, "last_probe_error": None, "probe_failures": 0, "next_probe_ms": None,
        }],
    }))


@pytest.fixture
def old_program():  # type: ignore[no-untyped-def]
    old = OldProgram()
    try:
        yield old
    finally:
        old.end()


@pytest.fixture
def new_daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old_program: OldProgram):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(shutil, "which", lambda name, *_a, **_k: f"/usr/bin/{name}")
    monkeypatch.delenv("MOBE_CLAUDE_EXECUTABLE", raising=False)
    supervisor = Supervisor()
    supervisor.launches = launches = Launches(old_program)
    monkeypatch.setattr(members, "member_supervisor", lambda _: supervisor)
    closers: list[Any] = []

    def open_home(harness: str) -> tuple[Any, Launches]:
        home = tmp_path / "home"
        _old_home(home, harness, old_program)
        app = application(home)
        app._expire_previous_generation_lifecycle_state()
        connector = MemberTerminalConnector(
            app, inbox=SimpleNamespace(has_pending_work=lambda _: False), drain_member_turns=lambda: None,
            supervisor_for=members.member_supervisor)
        terminals = HarnessLauncher(
            interactive_connectors={"claude": connector}, python_delivery_gate=python_worker_delivery_gate,
            worker_channel_factory=lambda spec: build_worker_channel(
                actor=app.agents.require(spec.name).uri, session_ref=str(uuid4()), mobe_home=app.mobe_home,
                state_dir=app.state_dir))

        def start(spec: Any) -> Any:
            if spec.harness != "jev":
                return terminals.start(spec)
            launches.append(spec)
            return _Process()

        events = CorrelatedDomainEvents()
        actor = HarnessRuntimeActor(
            SimpleNamespace(start=start), event_sink=events, desired_state=app.desired_state,
            automatic_restore_allowed=connector.automatic_restore_allowed,
            agent_identity=AgentIdentityProjectionView(app._agent_session_domains),
            actor_host_fallback=module_actor_host_registry, desired_state_io_factory=DesiredStateIoPort,
            orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process,
            orphan_state_path=home / "orphan-processes.json")
        app._harnesses = HarnessPortClient(actor, events)
        launches.maintenance_round = actor.collect_orphans
        app._presence = SimpleNamespace(actor_online=lambda _: False, is_blocked=lambda _: False)
        app._inbox = SimpleNamespace(receive=lambda _: None, has_received=lambda _: False,
                                     has_fetched=lambda _: False, discard_retries=lambda **_: None)

        def registration(*_args: Any) -> Any:
            return SimpleNamespace(close=lambda: None)

        app._start_lifecycle_manager(
            transport=SimpleNamespace(declare_liveliness=registration, subscribe=registration,
                                      declare_queryable=registration),
            inbox=app._inbox, local_delivery=SimpleNamespace(register_actor=registration), harnesses=app._harnesses)
        closers.extend([connector.close, lambda: actor.close_runtime(15), app._close])
        return app, launches

    yield open_home
    while closers:
        closers.pop()()


def _begin(app: Any, way: str, folder: Path) -> None:
    if way == "message":
        start_ended_member(app, app.agents.require("worker").uri)
    elif way == "start":
        assert app.handle("agent.start", {"name": "worker", "harness": "claude", "cwd": str(folder)})["ok"]
    else:
        app._register_restore_targets()
        app._restore_harnesses()


@pytest.mark.parametrize("old_state", ["alive", "ended"])
@pytest.mark.parametrize("way", ["message", "start", "restore"])
def test_the_new_program_starts_only_after_the_old_one_has_ended(
    tmp_path: Path, new_daemon: Any, old_program: OldProgram, way: str, old_state: str,
) -> None:
    app, launches = new_daemon("jev" if way == "restore" else "claude")
    if old_state == "ended":
        old_program.end()
    assert old_program.alive() is (old_state == "alive")
    _begin(app, way, tmp_path)
    _wait_for(lambda: len(launches) == 1, timeout=10.0)
    print(f"way={way} old={old_state} alive_when_the_new_one_was_launched={launches.old_was_alive}")
    assert launches.old_was_alive == [False]


@pytest.mark.parametrize("way", ["message", "start"])
def test_a_start_beside_an_old_program_that_cannot_be_recognised_says_what_to_do(
    tmp_path: Path, new_daemon: Any, old_program: OldProgram, way: str,
) -> None:
    old_program.recorded = None
    app, launches = new_daemon("claude")
    if way == "start":
        with pytest.raises(DaemonRequestError) as refusal:
            _begin(app, way, tmp_path)
        text = f"{refusal.value} {refusal.value.data}"
    else:
        _begin(app, way, tmp_path)

        def shown() -> str:
            row, = app.handle("agent.list", {})["agents"]
            return str((row.get("startupFailure") or {}).get("message"))

        _wait_for(lambda: "previous program" in shown(), timeout=10.0)
        text = shown()
    assert "mobe did not start 'worker'" in text and "Your messages are kept." in text
    assert "Start it again in two minutes" in text
    assert old_program.alive() and not launches


def test_the_maintenance_round_ends_the_old_program(new_daemon: Any, old_program: OldProgram) -> None:
    _, launches = new_daemon("claude")
    assert old_program.alive()
    launches.maintenance_round()
    _wait_for(lambda: not old_program.alive(), timeout=10.0)
    assert not launches
