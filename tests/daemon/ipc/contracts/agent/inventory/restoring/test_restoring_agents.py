"""What a user can do to an Agent the restarted daemon has not brought back yet.

The daemon application, its lifecycle manager and the harness actor are real;
the launcher is a double that counts starts and can hold them.  ``held`` means
registered and not decided, ``starting`` means its start has not returned.
Whatever the user does, one Agent never has two live processes.  The terminal
host answers the restore that no program of the Agent is left, as after a reboot.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any

import pytest

from mobe.core.app.composition.cells.reconcile import CellReconcileStartBarrier
from mobe.core.engine.teleport.errors import TeleportError
from mobe.core.engine.teleport.wiring.source import AppSourceHost
from mobe.core.runtime.harness.actor import io_port
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.identity.agents.registry.entity.support import enable_routines
from tests.support.members.model_binding import save_agent_model
from tests.support.restore_round import empty_terminal_host
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path

from ..enumeration import _application

_WAIT = 20.0


class _Launches:
    def __init__(self) -> None:
        self.starts = 0
        self.processes: list[_Process] = []
        self.entered = threading.Event()
        self.release = threading.Event()

    def start(self, _spec: Any) -> _Process:
        self.starts += 1
        self.entered.set()
        self.release.wait()
        process = _Process()
        self.processes.append(process)
        return process

    def live(self) -> int:
        return sum(process.running for process in self.processes)


def _eventually(predicate: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + _WAIT
    while not predicate():
        assert time.monotonic() < deadline, f"{what} never happened"
        time.sleep(0.02)


@pytest.fixture
def restarted(pinned_binary, managed_lifecycle, tmp_path) -> Iterator[tuple[Any, _Launches]]:
    """A daemon whose Agent ``foo`` ran before the restart and is now held."""

    home, cwd = tmp_path / "home", tmp_path / "work"
    home.mkdir(mode=0o700)
    cwd.mkdir()
    initial = _application(home)
    initial._cell_reconcile_barrier = CellReconcileStartBarrier(opened=False)
    with managed_lifecycle(initial, lambda _spec: _Process()) as app:
        save_agent_model(app, "foo", "pi", cwd=cwd)
        assert app.handle("agent.start", {"name": "foo", "harness": "pi", "cwd": str(cwd)})["running"]
    launches = _Launches()
    reopened = _application(home)
    reopened._cell_reconcile_barrier = CellReconcileStartBarrier(opened=False)
    with managed_lifecycle(reopened, launches.start) as app:
        app._inbox.pending_messages = lambda _actor: ()
        enable_routines(app, tmp_path)
        app._register_restore_targets()
        try:
            yield app, launches
        finally:
            launches.release.set()


def _restore(app: Any) -> None:
    with empty_terminal_host():
        app._restore_harnesses()


def _begin(app: Any, launches: _Launches) -> None:
    _restore(app)
    assert launches.entered.wait(_WAIT), "the restore start never began"


def _destroy(app: Any) -> Any:
    preview = app.handle("agent.destroy.preview", {"name": "foo"})
    return app.handle("agent.destroy", {"operationId": preview["operationId"]})


def _stop(app: Any) -> Any:
    return app.handle("agent.stop", {"name": "foo"})


def _start(app: Any) -> Any:
    return app.handle("agent.start", {"name": "foo", "harness": "pi"})


def test_starting_a_held_agent_replaces_its_restore(restarted) -> None:
    app, launches = restarted
    launches.release.set()

    assert _start(app)["running"]
    _restore(app)
    app._settle_harness_restore()

    assert (launches.starts, launches.live()) == (1, 1)


def test_starting_an_agent_twice_is_refused_while_its_restore_starts(restarted) -> None:
    app, launches = restarted
    _begin(app, launches)

    with pytest.raises(DaemonRequestError) as refused:
        _start(app)
    launches.release.set()
    app._settle_harness_restore()

    assert refused.value.code == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS
    assert (launches.starts, launches.live()) == (1, 1)


@pytest.mark.parametrize("end", [_destroy, _stop])
def test_ending_a_held_agent_starts_nothing(restarted, end) -> None:
    app, launches = restarted

    assert end(app)["ok"]
    _restore(app)
    app._settle_harness_restore()

    assert launches.starts == 0
    assert app.desired_state.load().harnesses == ()


def test_deleting_a_starting_agent_is_refused_until_its_start_has_ended(restarted) -> None:
    """The refused deletion has begun; repeating it later finishes it."""

    app, launches = restarted
    _begin(app, launches)

    with pytest.raises(DaemonRequestError) as refused:
        _destroy(app)
    launches.release.set()
    _eventually(lambda: not app._harnesses.actor.has_inflight_start("foo"), "the start's end")

    assert refused.value.code == ipc_errors.LIFECYCLE_OPERATION_UNSETTLED
    assert _destroy(app)["ok"]
    _eventually(lambda: launches.processes and not launches.live(), "the process's stop")
    assert launches.starts == 1
    assert app.desired_state.load().harnesses == ()


def test_stopping_a_starting_agent_leaves_no_process(restarted) -> None:
    app, launches = restarted
    _begin(app, launches)

    with ThreadPoolExecutor(1) as pool:
        ended = pool.submit(_stop, app)
        try:
            time.sleep(0.2)
        finally:
            launches.release.set()
        assert ended.result(_WAIT)["ok"]

    _eventually(lambda: launches.processes and not launches.live(), "the late process's stop")
    assert launches.starts == 1
    assert app.desired_state.load().harnesses == ()


def test_stopping_an_agent_before_its_program_is_launched_leaves_none(
    restarted, monkeypatch
) -> None:
    """The restore start is submitted, and its thread has not called the launcher."""

    app, launches = restarted
    launches.release.set()
    checking, checked = threading.Event(), threading.Event()
    check = io_port.validate_harness_cwd

    def slow_check(spec: Any) -> None:
        checking.set()
        assert checked.wait(_WAIT)
        check(spec)

    monkeypatch.setattr(io_port, "validate_harness_cwd", slow_check)
    _restore(app)
    assert checking.wait(_WAIT)
    with ThreadPoolExecutor(1) as pool:
        ended = pool.submit(_stop, app)
        try:
            wait([ended], timeout=1.0)
        finally:
            checked.set()
        assert ended.result(_WAIT)["ok"]

    _eventually(lambda: not app._harnesses.actor.has_inflight_start("foo"), "the start's end")
    assert launches.live() == 0
    assert app.desired_state.load().harnesses == ()


@pytest.mark.parametrize("begun", [False, True])
def test_an_agent_that_is_not_back_yet_cannot_move_to_another_machine(restarted, begun) -> None:
    app, launches = restarted
    if begun:
        _begin(app, launches)

    with pytest.raises(TeleportError, match="still starting") as refused:
        AppSourceHost(app).describe("foo")

    assert refused.value.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert [row.name for row in app.desired_state.load().harnesses] == ["foo"]
