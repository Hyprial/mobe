"""A stop by the user wins over a start that a message asked for, and two messages at once start one program.

Both starts read the stored member first and submit a lifecycle operation later. Each case stops at one of these
points with a hook or a barrier: the stop finishes in between, the stop is under way while the start waits behind it,
and two messages read the same failed wake before either submits.
"""

from __future__ import annotations

import shutil
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.terminals import members
from mobe.core.app.terminals.members import start_ended_member
from mobe.core.domain.pac.contracts.restore import PacRestoreFacts
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_message_start import _end_program, _listed
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)

HOUR_MS = 60 * 60 * 1000
WAIT = 20


def _stop(app):
    return app.lifecycle_down({"target": "worker", "all": False, "agentsOnly": True})


@pytest.fixture
def dormant(app, lifecycle_host, pinned_binary, monkeypatch):
    launched = []

    def launch(spec):
        if getattr(app, "_launch_overloaded", False):
            raise RuntimeError("overloaded")
        launched.append(spec)
        return _Process()

    app.agents.create("worker")
    assert app.agents.record_activity("worker") is True
    app.desired_state.upsert_harness(HarnessLaunchSpec(harness="codex", name="worker", headless=False))
    lifecycle_host(launch)
    app._pac_graph_authority = SimpleNamespace(restore_facts=lambda _: PacRestoreFacts(), close=lambda *_: True)
    later = int(time.time() * 1000) + 17 * HOUR_MS
    app._restore_now_ms = lambda: later
    monkeypatch.setattr(members, "restore_member", lambda *_: True)
    app._restore_harnesses()
    assert app.agents.projection("worker").restore_disposition is not None
    return launched


def _wake(app):
    return app._wake_dormant_agent("worker", reason="pending-work", new_message=True)


def _miss_the_program(app, monkeypatch):
    found = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None)
    assert not _wake(app)
    monkeypatch.setattr(shutil, "which", found)


def _wake_operations(app):
    with app._lifecycle_manager._store._state_db.read() as db:
        return db.execute("SELECT COUNT(*) FROM lifecycle_operations WHERE operation_id LIKE 'resume-wake:%'"
                          ).fetchone()[0]


def _before_the_wake_submits(app, monkeypatch, step):
    run = app._run_lifecycle_operation

    def hooked(operation, **kwargs):
        if operation.operation_id.startswith("resume-wake:"):
            step()
        return run(operation, **kwargs)

    monkeypatch.setattr(app, "_run_lifecycle_operation", hooked)


@pytest.mark.parametrize("failed_before", [False, True])
def test_a_stop_that_finished_before_the_wake_submits_wins(app, dormant, monkeypatch, failed_before):
    if failed_before:
        _miss_the_program(app, monkeypatch)
    _before_the_wake_submits(app, monkeypatch, lambda: _stop(app))
    assert not _wake(app)
    assert not dormant
    assert app.desired_state.load().harnesses == ()
    assert "startupFailure" not in _listed(app)


def test_a_stop_that_is_under_way_while_the_wake_waits_wins(app, dormant, monkeypatch):
    stopping, submitted, release = threading.Event(), threading.Event(), threading.Event()
    engine = app._lifecycle_manager._effects_engine
    perform = engine._perform

    def held(operation_id, *args, **kwargs):
        if operation_id.startswith("lifecycle-down:"):
            stopping.set()
            assert release.wait(WAIT)
        return perform(operation_id, *args, **kwargs)

    monkeypatch.setattr(engine, "_perform", held)
    submit = app._lifecycle_manager.submit

    def watched(operation):
        admitted = submit(operation)
        if operation.operation_id.startswith("resume-wake:"):
            submitted.set()
        return admitted

    monkeypatch.setattr(app._lifecycle_manager, "submit", watched)
    woken = []
    stop, wake = threading.Thread(target=_stop, args=(app,)), threading.Thread(target=lambda: woken.append(_wake(app)))
    stop.start()
    assert stopping.wait(WAIT)
    wake.start()
    assert submitted.wait(WAIT)
    release.set()
    stop.join(WAIT)
    wake.join(WAIT)
    assert woken == [False] and not dormant
    assert app.desired_state.load().harnesses == ()


def test_two_messages_at_once_start_one_program_once(app, dormant, monkeypatch):
    _miss_the_program(app, monkeypatch)
    before = _wake_operations(app)
    both = threading.Barrier(2, timeout=WAIT)
    _before_the_wake_submits(app, monkeypatch, both.wait)
    woken = []
    messages = [threading.Thread(target=lambda: woken.append(_wake(app))) for _ in range(2)]
    for message in messages:
        message.start()
    for message in messages:
        message.join(WAIT)
    assert woken == [True, True]
    assert len(dormant) == 1 and _wake_operations(app) == before + 1


def test_a_stop_wins_over_the_start_of_a_program_that_ended(app, interactive_member, monkeypatch):
    supervisor, _, _ = interactive_member
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, session_ref: None)
    _end_program(app, supervisor)
    start = app.start_agent

    def stopped_first(params):
        _stop(app)
        return start(params)

    monkeypatch.setattr(app, "start_agent", stopped_first)
    start_ended_member(app, app.agents.require("worker").uri)
    assert len(supervisor.launches) == 1
    assert app.desired_state.load().harnesses == ()
    assert "startupFailure" not in _listed(app)


def test_a_message_after_a_wake_that_failed_for_another_reason_tries_again(app, dormant, monkeypatch):
    _miss_the_program(app, monkeypatch)
    app._launch_overloaded = True
    assert not _wake(app)
    app._launch_overloaded = False
    assert _wake(app)
    assert len(dormant) == 1
