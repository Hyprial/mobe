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

from .test_restoring_agents import _WAIT, _destroy, _start, restarted  # noqa: F401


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


@pytest.mark.parametrize("end", [_destroy, lambda app: app.handle("agent.stop", {"name": "foo"})])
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


def test_a_decision_that_fails_shows_as_failed_and_a_start_repairs_it(
    restarted, monkeypatch  # noqa: F811
) -> None:
    app, launches = restarted
    launches.release.set()

    def unreadable(_specs: Any) -> Any:
        raise RuntimeError("the restore policy cannot be read")

    with monkeypatch.context() as patch:
        patch.setattr(app, "_classify_restore_specs", unreadable)
        app._restore_harnesses()
        app._settle_harness_restore()

    row = next(row for row in app._harnesses.status() if row["name"] == "foo")
    assert (row["state"], row["running"], bool(row.get("starting"))) == ("failed", False, False)
    assert "the restore policy cannot be read" in str(row)
    assert [item.status for item in app.desired_state.load().harnesses] == ["failed"]
    assert launches.starts == 0

    assert _start(app)["running"]
    assert launches.live() == 1
