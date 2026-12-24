"""What a user does to an Agent while the daemon is still deciding about it (#2518).

The decision is held where it asks the terminal host.  Whatever the user did
meanwhile stands: the late decision starts no second process and brings nothing
back.  A decision that fails shows as a failed Agent, not as a stopped one.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from mobe.core.app.terminals import members

from .test_restoring_agents import _WAIT, _destroy, _eventually, _start, _stop, restarted  # noqa: F401


@pytest.fixture
def deciding(restarted, monkeypatch) -> Iterator[tuple[Any, Any, Callable[[], None]]]:  # noqa: F811
    app, launches = restarted
    launches.release.set()
    asked, answer = threading.Event(), threading.Event()

    def terminal_host(*_args: Any) -> bool:
        asked.set()
        answer.wait()
        return True

    monkeypatch.setattr(members, "restore_member", terminal_host)
    with ThreadPoolExecutor(1) as pool:
        round_ = pool.submit(app._restore_harnesses)

        def finish() -> None:
            answer.set()
            round_.result(_WAIT)
            app._settle_harness_restore()

        try:
            assert asked.wait(_WAIT)
            yield app, launches, finish
        finally:
            answer.set()


@pytest.mark.parametrize("end", [_destroy, _stop])
def test_an_agent_ended_meanwhile_does_not_come_back(deciding, end) -> None:
    app, launches, finish = deciding

    assert end(app)["ok"]
    finish()

    assert launches.starts == 0
    assert app.desired_state.load().harnesses == ()


def test_an_agent_started_meanwhile_has_one_process(deciding) -> None:
    app, launches, finish = deciding

    assert _start(app)["running"]
    finish()

    assert (launches.starts, launches.live()) == (1, 1)


def test_an_agent_stopped_and_started_meanwhile_has_one_process(deciding) -> None:
    app, launches, finish = deciding

    assert app.handle("agent.stop", {"name": "foo"})["ok"]
    assert _start(app)["running"]
    finish()

    assert (launches.starts, launches.live()) == (1, 1)


def _unreadable(_specs: Any) -> Any:
    raise RuntimeError("the restore policy cannot be read")


@pytest.mark.parametrize("readable", [True, False])
@pytest.mark.parametrize(
    "stop", [lambda app: app.stop_event.set(), lambda app: app._harnesses.halt_starts()]
)
def test_a_daemon_that_began_to_stop_starts_nothing_and_saves_no_failure(
    deciding, monkeypatch, stop, readable
) -> None:
    app, launches, finish = deciding
    if not readable:
        monkeypatch.setattr(app, "_classify_restore_specs", _unreadable)

    stop(app)
    finish()
    for worker in app._restore_workers:
        worker.join(_WAIT)
        assert not worker.is_alive()

    _eventually(lambda: not app._harnesses.actor.has_inflight_start("foo"), "the start's end")
    assert launches.starts == 0
    assert [item.status for item in app.desired_state.load().harnesses] == ["running"]


def test_a_decision_that_fails_shows_as_failed_and_a_start_repairs_it(
    restarted, monkeypatch  # noqa: F811
) -> None:
    app, launches = restarted
    launches.release.set()

    with monkeypatch.context() as patch:
        patch.setattr(app, "_classify_restore_specs", _unreadable)
        app._restore_harnesses()
        app._settle_harness_restore()

    row = next(row for row in app._harnesses.status() if row["name"] == "foo")
    assert (row["state"], row["running"], bool(row.get("starting"))) == ("failed", False, False)
    assert "the restore policy cannot be read" in str(row)
    assert [item.status for item in app.desired_state.load().harnesses] == ["failed"]
    assert launches.starts == 0

    assert _start(app)["running"]
    assert launches.live() == 1
