"""The daemon after one that ended while an Agent waited for its SDK (#2237).

Boot restore, member reconcile, lifecycle coordinator and store are the
product's.  Nothing of the interrupted wait is taken up again; only the user
starts the Agent.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from mobe.core.runtime.agent.desired_state.documents import stored_start_failure
from mobe.kernel.impl.contracts.daemon.ipc_errors import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_own_member_restore import _settled
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _digest,
    _member,
    _rows,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _shut_down,
    _template_rules,
    real_rig as real_rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _boot,
    _durable_rows,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.dependency.test_daemon_restart import (
    _INTERRUPTED,
    _NOT_COMING,
    _Waiting,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)


@pytest.fixture(name="waiting")
def _waiting(real_rig: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Waiting]:
    rig = _Waiting(real_rig, monkeypatch)
    yield rig
    rig.close()


@pytest.fixture(name="restart")
def _restart(waiting: _Waiting, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """End the daemon normally and boot the next one on the same home."""

    def restart() -> None:
        home = _shut_down(waiting.app)
        waiting.app, waiting.launcher, waiting.close = _boot(home, monkeypatch)
        monkeypatch.setattr(waiting.launcher, "prepare_start", waiting._prepare, raising=False)
        waiting.asked = 0

    return restart


def _reason(app: Any) -> str | None:
    state = app.desired_state.load()
    failure = stored_start_failure(state, _durable_rows(app)[0])
    return None if failure is None else failure[0]


def _last_error(app: Any, cell: Any) -> str | None:
    member = _member(app, cell.cell_id)
    return None if member is None else member.last_error


def _settles(waiting: _Waiting, cell: Any) -> None:
    digest = _digest(*_template_rules())
    wait_until(
        lambda: (waiting.tick(), _settled(waiting.app, cell.cell_id, digest))[1], timeout=30.0
    )


def _wait_for_the_first_answer(waiting: _Waiting) -> None:
    cell = waiting.restore()
    wait_until(lambda: waiting.member_failed(cell), timeout=30.0)
    wait_until(lambda: _durable_rows(waiting.app)[0].status == "failed", timeout=5.0)


@pytest.mark.parametrize("ending", ["interrupted", "exhausted"])
def test_nothing_starts_until_the_user_starts_it(
    waiting: _Waiting, restart: Callable[[], None], ending: str
) -> None:
    _wait_for_the_first_answer(waiting)
    if ending == "exhausted":
        waiting.exhausted = True
        wait_until(
            lambda: (waiting.tick(), _rows(waiting.app, "foo")[0].state == "failed")[1],
            timeout=30.0,
        )
        waiting.exhausted = False
        assert waiting.app._harnesses.drain_failed_events() == ("claude:foo",)
    reason = _INTERRUPTED if ending == "interrupted" else _NOT_COMING
    wait_until(lambda: _reason(waiting.app) == reason, timeout=5.0)

    restart()
    app = waiting.app
    cell = waiting.restore()
    wait_until(lambda: _last_error(app, cell) == "member-held", timeout=30.0)
    until = time.monotonic() + 2.0
    while time.monotonic() < until:
        waiting.tick()
    assert (waiting.asked, waiting.launcher.launches) == (0, [])
    assert [row.status for row in _durable_rows(app)] == ["failed"]
    assert _reason(app) == reason
    assert app._harnesses.drain_failed_events() == ()

    waiting.downloaded.set()
    start = {"name": "foo", "harness": "claude", "cwd": waiting.workspace}
    assert app.handle("agent.start", start)["ok"] is True
    assert [row.status for row in _durable_rows(app)] == ["running"]
    assert _reason(app) is None
    _settles(waiting, cell)
    assert len(waiting.launcher.launches) == 1


def test_a_manual_start_that_waits_is_over_after_a_restart_too(
    waiting: _Waiting, restart: Callable[[], None]
) -> None:
    waiting.downloaded.set()
    _settles(waiting, waiting.restore())
    [(_, _, process)] = waiting.launcher.launches
    waiting.downloaded.clear()
    process.stop()
    wait_until(
        lambda: (waiting.tick(), _rows(waiting.app, "foo")[0].awaits_dependency)[1], timeout=30.0
    )
    start = {"name": "foo", "harness": "claude", "cwd": waiting.workspace}
    with pytest.raises(DaemonRequestError):
        waiting.app.handle("agent.start", start)
    assert _reason(waiting.app) == _INTERRUPTED

    restart()
    waiting.restore()
    until = time.monotonic() + 2.0
    while time.monotonic() < until:
        waiting.tick()
    assert (waiting.asked, waiting.launcher.launches) == (0, [])
    assert _reason(waiting.app) == _INTERRUPTED
