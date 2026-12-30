"""The undo of a failed start that cannot be saved holds up that Agent only (#3037).

The failed save used to be answered with an empty correlation id. That raised, every
new actor generation got the same completion again, and after a few of them no Agent
could be started or stopped until the daemon was restarted.
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from threading import Event, Lock
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.composition.cells import close_cell_runtime
from mobe.core.app.composition.cells.reconcile import CellReconcileStartBarrier
from mobe.core.app.lifecycle.lifecycle_coordinator import _StepEffects
from mobe.core.runtime.agent import HarnessMemberOwnerConflict, StoppedHarnessSuperseded
from mobe.core.runtime.agent.interface import DesiredStateOperation
from mobe.core.runtime.ports import HarnessLifecycleTerminalized, TerminalizeHarnessLifecycleCommand
from mobe.kernel import AdmissionResult, DaemonRequestError, ipc_errors
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import _copy_restart_state
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.daemon.ipc.contracts.agent.inventory.enumeration import _application
from tests.support.agent_destroy import destroy_agent
from tests.support.members.model_binding import configure_cells, save_agent_model
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path

_WAIT = 20.0
_STEP = 3.0
_OPERATION = 3.5
_OCCUPIED = HarnessMemberOwnerConflict("the member is occupied")
_SUPERSEDED = StoppedHarnessSuperseded("the stopped member changed")


class _Launches:
    def __init__(self) -> None:
        self.broken = {"foo"}
        self.before: Callable[[], object] = lambda: None

    def start(self, spec: Any) -> _Process:
        self.before()
        if spec.name in self.broken:
            raise RuntimeError("the worker cannot start")
        return _Process()


@contextmanager
def _refused(
    app: Any, monkeypatch: pytest.MonkeyPatch, error: Exception = OSError(28, "No space left on device")
) -> Iterator[None]:
    with monkeypatch.context() as patch:
        def refuse(*_args: Any, **_kwargs: Any) -> bool:
            raise error

        patch.setattr(app.desired_state, "rollback_harness_lifecycle", refuse)
        yield


@contextmanager
def _database_locked(app: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Another connection holds the write lock during every try to save the undo."""

    undo = app.desired_state.rollback_harness_lifecycle
    other = sqlite3.connect(app.state_db.path, isolation_level=None, check_same_thread=False)
    monkeypatch.setattr(app.state_db, "_lock_acquire_budget_seconds", 0.0)
    guard, held = Lock(), [True]

    def locked(*args: Any, **kwargs: Any) -> bool:
        with guard:
            if not held:
                return undo(*args, **kwargs)
            other.execute("BEGIN IMMEDIATE")
            try:
                return undo(*args, **kwargs)
            finally:
                other.execute("ROLLBACK")

    with monkeypatch.context() as patch:
        patch.setattr(app.desired_state, "rollback_harness_lifecycle", locked)
        try:
            yield
        finally:
            with guard:
                held.clear()
                other.close()


def _shorter_operations(monkeypatch: pytest.MonkeyPatch) -> None:
    create = _StepEffects.__init__

    def shorter(self: Any, *args: Any, **kwargs: Any) -> None:
        create(self, *args, **kwargs)
        self._operation_deadline = _OPERATION

    monkeypatch.setattr(_StepEffects, "__init__", shorter)


@pytest.fixture
def failing(app, pinned_binary, lifecycle_host, tmp_path, monkeypatch) -> Iterator[Any]:
    """``foo`` cannot start; the tests choose what keeps its undo from being saved."""

    launches = _Launches()
    app._cell_reconcile_barrier = CellReconcileStartBarrier(opened=False)
    assert configure_cells(app, monkeypatch) is not None
    lifecycle_host(launches.start)
    app._routine_service = SimpleNamespace(list=lambda: {"routines": []}, close=lambda: None)
    pool = ThreadPoolExecutor(1)
    _shorter_operations(monkeypatch)
    app._harnesses._timeout = _STEP

    def start(name: str) -> Any:
        save_agent_model(app, name, "pi", cwd=tmp_path)
        return app.handle("agent.start", {"name": name, "harness": "pi", "cwd": str(tmp_path)})

    failures: list[str] = []
    app.said = []
    app._harnesses.actor._logger = lambda *event, **fields: app.said.append((*event, fields))
    settle = app._harnesses.actor._settle_desired

    def observed(completion: Any) -> None:
        settle(completion)
        if completion.request.context[0] == "failed_ensure" and completion.error_code:
            failures.append(completion.error_code)

    monkeypatch.setattr(app._harnesses.actor, "_settle_desired", observed)
    yield launches, start, failures, lambda: pool.submit(start, "foo")
    pool.shutdown()
    close_cell_runtime(app)


def _said(app: Any) -> list[Any]:
    return [event for event in app.said if "undo" in event[2]]


def _undo_saved(app: Any) -> bool:
    return any(event[2] == "harness.undo_saved" for event in _said(app))


def _answers(app: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What is published for the start of ``foo``, by its correlation id."""

    kept: list[Any] = []
    actor = app._harnesses.actor
    publish = actor._publish_event

    def published(event: Any) -> None:
        if getattr(event, "correlation_id", "").startswith("lifecycle:lifecycle-start:"):
            kept.append(event)
        publish(event)

    monkeypatch.setattr(actor, "_publish_event", published)
    return kept


def _eventually(app: Any, predicate: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + _WAIT
    while not predicate():
        assert time.monotonic() < deadline, f"{what} never happened"
        app._harnesses.reconcile()
        time.sleep(0.05)


@pytest.mark.parametrize(
    ("trouble", "error"),
    [
        (_refused, "OSError"),
        (_database_locked, "OperationalError"),
        (partial(_refused, error=_OCCUPIED), "HarnessMemberOwnerConflict"),
        (partial(_refused, error=_SUPERSEDED), "StoppedHarnessSuperseded"),
    ],
    ids=["disk-full", "database-locked", "owner-conflict", "superseded"],
)
def test_other_agents_start_and_stop_and_the_undo_is_saved_later(
    app, failing, monkeypatch, trouble, error
) -> None:
    launches, start, failures, begin = failing
    generation = app._harnesses.generation

    with trouble(app, monkeypatch):
        started = begin()
        _eventually(app, lambda: len(failures) >= 3, "the third try to save the undo")
        assert start("bar")["running"]
        assert app.handle("agent.stop", {"name": "bar"})["removed"] == ["pi:bar"]
        held = next(row for row in app._harnesses.status() if row["id"] == "pi:foo")
        assert error in held["error"] and "undo" in held["error"]
    _eventually(app, lambda: _undo_saved(app), "the saved undo")

    assert set(failures) == {error}
    assert app._harnesses.generation == generation
    with pytest.raises(DaemonRequestError):
        started.result(_WAIT)
    assert app.desired_state.load().harnesses == ()
    said = _said(app)
    assert [event[:3] for event in said] == [
        ("error", "daemon", "harness.undo_not_saved"), ("info", "daemon", "harness.undo_saved"),
    ]
    assert error in said[0][3]["detail"]
    assert {event[3]["harness_id"] for event in said} == {"pi:foo"}
    launches.broken.clear()
    assert start("foo")["running"]


def _stop(app: Any) -> Any:
    return app.handle("agent.stop", {"name": "foo"})


def _delete(app: Any) -> Any:
    return destroy_agent(app, "foo")


@pytest.mark.parametrize(
    ("ask", "code", "least", "limit"),
    [
        (_stop, ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS, _STEP, 15.0),
        (_delete, ipc_errors.LIFECYCLE_OPERATION_UNSETTLED, 0.0, 1.0),
    ],
)
def test_stop_and_delete_answer_while_the_undo_is_not_saved(
    app, failing, monkeypatch, ask, code, least, limit
) -> None:
    _launches, _start, failures, begin = failing

    with _refused(app, monkeypatch):
        started = begin()
        _eventually(app, lambda: failures, "the first try to save the undo")
        asked = time.monotonic()
        with pytest.raises(DaemonRequestError) as refused:
            ask(app)
        took = time.monotonic() - asked
    _eventually(app, lambda: _undo_saved(app) and started.done(), "the saved undo")

    print(f"answered after {took:.1f}s: {refused.value.code}: {refused.value}")
    assert refused.value.code == code
    assert least <= took < limit
    assert not app._harnesses.actor.has_inflight_start("foo")


_CONTEXTS = {
    "failed_ensure": ("an unknown attempt",),
    "mark_failed": ("pi", "foo"),
    "restore_mark_failed": ("an unknown batch", "pi:foo", 1, 1),
}


@pytest.mark.parametrize("error", [OSError("the disk is full"), _OCCUPIED, _SUPERSEDED], ids=lambda error: type(error).__name__
)
@pytest.mark.parametrize("kind", _CONTEXTS)
def test_a_failed_save_that_answers_no_request_ends_quietly(
    app, failing, monkeypatch, kind, error
) -> None:
    """These three saves carry no request, so there is nobody to answer.

    The ``OSError`` cases of ``mark_failed`` and ``restore_mark_failed`` never failed;
    they only guard against a step back.
    """

    _launches, start, _failures, _begin = failing
    generation = app._harnesses.generation
    settled: list[str] = []
    actor = app._harnesses.actor
    acknowledge = actor._persistence.acknowledge

    def refuse(*_args: Any, **_kwargs: Any) -> bool:
        raise error

    def acknowledged(request: Any) -> bool:
        settled.append(request.context[0])
        return acknowledge(request)

    monkeypatch.setattr(app.desired_state, "mark_harness_failed", refuse)
    monkeypatch.setattr(actor._persistence, "acknowledge", acknowledged)
    actor._persist_desired(
        DesiredStateOperation.MARK_HARNESS_FAILED, None, ("pi", "foo"),
        context=(kind, *_CONTEXTS[kind]),
    )

    _eventually(app, lambda: kind in settled, "the end of the save")
    assert app._harnesses.generation == generation
    assert start("bar")["running"]


def test_a_refused_undo_answers_the_start_once(app, failing, monkeypatch) -> None:
    _launches, start, _failures, begin = failing
    persistence = app._harnesses.actor._persistence
    submit, answers = persistence.submit, _answers(app, monkeypatch)
    refused: list[Any] = []

    def full(request: Any) -> Any:
        if request.context[0] == "failed_ensure" and len(refused) < 3:
            refused.append(request)
            return AdmissionResult.OVERLOADED
        return submit(request)

    monkeypatch.setattr(persistence, "submit", full)
    started = begin()

    _eventually(app, lambda: _undo_saved(app) and started.done(), "the saved undo")
    assert len(refused) == 3
    assert [type(answer).__name__ for answer in answers] == ["LifecycleMutationFailed"]


@pytest.mark.parametrize("ending_first", [True, False])
def test_the_end_of_the_daemon_and_the_undo_answer_the_start_once(
    app, failing, monkeypatch, ending_first
) -> None:
    """The daemon ends while the undo is tried again: both save it, one answers."""

    _launches, _start, failures, begin = failing
    answers = _answers(app, monkeypatch)
    actor, undo = app._harnesses.actor, app.desired_state.rollback_harness_lifecycle
    trying, go = Event(), Event()

    def held(*args: Any, **kwargs: Any) -> bool:
        trying.set()
        assert go.wait(_WAIT)
        return undo(*args, **kwargs)

    with _refused(app, monkeypatch):
        started = begin()
        _eventually(app, lambda: failures, "the first try to save the undo")
    with monkeypatch.context() as patch, ThreadPoolExecutor(1) as ending:
        if ending_first:
            patch.setattr(actor, "_repeat_failed_stops", lambda: None)
        else:
            patch.setattr(app.desired_state, "rollback_harness_lifecycle", held)
            _eventually(app, trying.is_set, "the next try to save the undo")
        ended = ending.submit(
            app._harnesses.call,
            TerminalizeHarnessLifecycleCommand("the-end", "DAEMON_STOPPING", "the daemon stops"),
            HarnessLifecycleTerminalized,
        )
        go.set()
        ended.result(_WAIT)
    _eventually(app, lambda: _undo_saved(app) and started.done(), "the saved undo")
    assert [type(answer).__name__ for answer in answers] == ["LifecycleMutationFailed"]


class _ReadBetween(dict):
    """The ended starts; something happens right after a reader has copied them."""

    def __init__(self, between: Callable[[], object]) -> None:
        super().__init__()
        self._between = between

    def copy(self) -> dict[Any, Any]:
        seen = dict(self)
        self._between()
        return seen


def test_a_start_counts_as_unfinished_until_its_undo_is_saved(app, failing, monkeypatch) -> None:
    """Also when it is ended between the two reads, and during the first save."""

    launches, _start, _failures, begin = failing
    actor, undo = app._harnesses.actor, app.desired_state.rollback_harness_lifecycle
    launching, launched, saving, save = Event(), Event(), Event(), Event()

    def blocked() -> None:
        launching.set()
        assert launched.wait(_WAIT)

    def held(*args: Any, **kwargs: Any) -> bool:
        saving.set()
        assert save.wait(_WAIT)
        return undo(*args, **kwargs)

    def end_the_start() -> None:
        if not launched.is_set():
            app._harnesses.end_unfinished_starts(("foo",), None, timeout=0.5)
            launched.set()
            assert saving.wait(_WAIT)
            wait_until(lambda: not actor._start_inflight, timeout=_WAIT)

    launches.before = blocked
    monkeypatch.setattr(app.desired_state, "rollback_harness_lifecycle", held)
    monkeypatch.setattr(actor, "_lifecycle_ensure_failure_fences", _ReadBetween(end_the_start))
    started = begin()
    try:
        assert launching.wait(_WAIT)
        while_ending = actor.has_inflight_start("foo")
        end_the_start()
        while_saving = actor.has_inflight_start("foo")
    finally:
        launched.set()
        save.set()

    with pytest.raises(DaemonRequestError):
        started.result(_WAIT)
    assert (while_ending, while_saving) == (True, True)
    wait_until(lambda: not actor.has_inflight_start("foo"), timeout=_WAIT)


def test_a_saved_undo_leaves_the_error_of_a_newer_start(app, failing, monkeypatch) -> None:
    _launches, _start, failures, begin = failing

    with _refused(app, monkeypatch):
        started = begin()
        _eventually(app, lambda: failures, "the first try to save the undo")
        record = app._harnesses.actor._records["pi:foo"]
        same = record.last_error
        assert "undo" in same
        record.launch_attempt_token = "a newer start"
        record.last_error = same
    _eventually(app, lambda: _undo_saved(app) and started.done(), "the saved undo")
    assert record.last_error == same


@pytest.mark.parametrize("when", ["failed", "between-tries"])
def test_a_deletion_does_not_trip_over_an_undo_that_is_being_saved(app, failing, monkeypatch, when) -> None:
    """The undo takes long enough here for the deletion to meet it, if it could.

    A deletion between two tries waits for that start and passes on its failure.
    """

    _launches, _start, _failures, begin = failing
    actor, undo = app._harnesses.actor, app.desired_state.rollback_harness_lifecycle
    launches: list[Any] = []

    def slow(*args: Any, **kwargs: Any) -> bool:
        time.sleep(0.5)
        return undo(*args, **kwargs)

    _launches.before = lambda: launches.append(None)
    monkeypatch.setattr(app.desired_state, "rollback_harness_lifecycle", slow)
    app._inbox.pending_messages = lambda _recipient: ()
    started = begin()
    if when == "failed":
        with pytest.raises(DaemonRequestError):
            started.result(_WAIT)
    else:
        wait_until(lambda: launches and not actor._start_inflight, timeout=_WAIT)
        assert not started.done()
        with pytest.raises(DaemonRequestError) as waited:
            _delete(app)
        assert waited.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE
    _delete(app)
    assert app.agents.get("foo") is None
    with pytest.raises(DaemonRequestError) as start_failed:
        started.result(_WAIT)
    assert start_failed.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE


@pytest.mark.parametrize("operation_ended", [False, True], ids=["still-open", "already-ended"])
def test_a_killed_daemon_leaves_the_agent_startable(
    tmp_path, managed_lifecycle, pinned_binary, monkeypatch, operation_ended
) -> None:
    """The real order at startup, on the files a kill leaves while the undo cannot be saved.

    The receipt is first entered in the journal, so the direct undo at startup leaves
    it out.  An operation that is still open is undone by the lifecycle manager.  One
    that had ended is not looked at again: its resource stays marked as active until
    the next start or stop puts it right.
    """

    home, killed, work = (tmp_path / name for name in ("home", "killed", "work"))
    home.mkdir(mode=0o700)
    work.mkdir()
    _shorter_operations(monkeypatch)
    launches = _Launches()
    ask = {"name": "foo", "harness": "pi", "cwd": str(work)}

    def undo_open(app: Any) -> bool:
        return any(
            fence.undo_error for fence in app._harnesses.actor._lifecycle_ensure_failure_fences.copy().values()
        )

    initial = _application(home)
    initial._cell_reconcile_barrier = CellReconcileStartBarrier(opened=False)
    with (
        managed_lifecycle(initial, launches.start) as app,
        ThreadPoolExecutor(1) as pool,
    ):
        save_agent_model(app, "foo", "pi", cwd=work)
        app._harnesses._timeout = _STEP
        with _refused(app, monkeypatch):
            started = pool.submit(app.handle, "agent.start", ask)
            _eventually(app, lambda: undo_open(app) or started.done(), "the first try to save the undo")
            if operation_ended:
                with pytest.raises(DaemonRequestError):
                    started.result(_WAIT)
                wait_until(lambda: not app._state_persistence.settled_journal.pending(), timeout=_WAIT)
            assert undo_open(app)
            _copy_restart_state(app.state_db, killed)
        _eventually(app, lambda: not undo_open(app) and started.done(), "the end of the start")
    app._close_home_lease()
    shutil.rmtree(home)
    shutil.copytree(killed, home)

    reopened = _application(home)
    reopened._cell_reconcile_barrier = CellReconcileStartBarrier(opened=False)
    with _refused(reopened, monkeypatch):
        journal = reopened._state_persistence.settled_journal
        assert len(reopened.desired_state.load().lifecycle_receipts) >= 1
        assert bool(journal.pending()) is not operation_ended
        reopened._expire_previous_generation_lifecycle_state()
        assert reopened.desired_state.load().lifecycle_receipts == ()
        launches.broken.clear()
        try:
            with managed_lifecycle(reopened, launches.start):
                wait_until(lambda: not journal.pending(), timeout=_WAIT)
                held = next(
                    item for item in reopened.desired_state.load().lifecycle_resources
                    if item.resource_key == "harness:pi:foo"
                )
                assert held.active is operation_ended
                for _again in range(2):
                    assert reopened.handle("agent.start", ask)["running"]
                    assert reopened.handle("agent.stop", {"name": "foo"})["removed"] == ["pi:foo"]
        finally:
            reopened._close_home_lease()
