"""What ``agent list`` and ``agent top`` say while and after an SDK download (#2237).

An Agent is stored as ``failed`` before its download begins.  Until the
download has ended without success nobody may read that as a failed start.
The daemons, their restart, restore and store are the product's.
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.cli.commands.daemon.top import _render_top
from mobe.core.app.application.messaging.status import snapshots
from mobe.core.app.status import build_actor_status_snapshot
from mobe.core.runtime.harness.actor.contracts import HarnessProjection, _Record
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import _rows
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.dependency.restart.test_next_life import (
    _reason,
    _restart as _restart,
    _settles,
    _wait_for_the_first_answer,
    _waiting as _waiting,
)
from tests.daemon.harnesses.agent_sdk.dependency.test_daemon_restart import (
    _INTERRUPTED,
    _NOT_COMING,
    _PENDING,
    _edit_model,
    _Waiting,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

_DOWNLOADING = "正在下载依赖 claude-agent-sdk，完成后自动启动；进度见 mobe agent top"
_GAVE_UP = "下载依赖 claude-agent-sdk 失败，请手动启动：网络错误"


def _listed(app: Any) -> dict[str, Any]:
    [row] = app.handle("agent.list", {})["agents"]
    return row


def _top(app: Any) -> tuple[dict[str, Any], str]:
    payload = app.handle("top.snapshot", {})
    [row] = payload["actors"]
    line = next(line for line in _render_top(payload, wide=False).splitlines() if line.startswith("foo"))
    return row, line


def _run_out(waiting: _Waiting) -> None:
    waiting.exhausted = True
    wait_until(
        lambda: (waiting.tick(), _rows(waiting.app, "foo")[0].state == "failed")[1], timeout=30.0
    )
    wait_until(lambda: _reason(waiting.app) == _NOT_COMING, timeout=5.0)


def test_a_running_download_is_shown_as_a_start(waiting: _Waiting) -> None:
    _wait_for_the_first_answer(waiting)
    row = _listed(waiting.app)
    assert (row["runState"]["state"], row["runState"]["reason"]) == ("starting", "start-pending")
    assert row["startupFailure"]["message"] == _DOWNLOADING
    top, line = _top(waiting.app)
    assert top["error"] == _PENDING
    assert top["runState"]["state"] == "starting"
    assert _PENDING in line
    for text in (row["startupFailure"]["message"], line):
        assert "失败" not in text and "failed" not in text
    assert waiting.app._harnesses.drain_failed_events() == ()


def test_the_model_of_a_waiting_agent_is_the_one_of_its_record(waiting: _Waiting) -> None:
    before = _listed(waiting.app)["model"]
    _edit_model(waiting.app)
    _wait_for_the_first_answer(waiting)
    assert _listed(waiting.app)["model"] == before
    assert "opus" not in _top(waiting.app)[1]


def test_the_next_daemon_life_says_that_the_download_was_interrupted(
    waiting: _Waiting, restart: Callable[[], None]
) -> None:
    _wait_for_the_first_answer(waiting)
    restart()
    for step in ("before the restore", "after it"):
        if step == "after it":
            waiting.restore()
        row = _listed(waiting.app)
        assert row["startupFailure"]["message"] == _INTERRUPTED, step
        assert row["startupFailure"]["code"] == "HARNESS_START_FAILED"
        assert row["runState"]["state"] != "starting"
        top, line = _top(waiting.app)
        assert top["error"] == _INTERRUPTED, step
        assert f"offline (proc n/a): {_INTERRUPTED}" in line


@pytest.mark.parametrize("life", ["same", "next"])
def test_a_download_given_up_is_shown_with_its_cause(
    waiting: _Waiting, restart: Callable[[], None], life: str
) -> None:
    _wait_for_the_first_answer(waiting)
    _run_out(waiting)
    if life == "next":
        restart()
        waiting.restore()
    row = _listed(waiting.app)
    assert row["startupFailure"]["message"] == _GAVE_UP
    assert row["runState"]["state"] != "starting"
    top, line = _top(waiting.app)
    assert top["error"] == _NOT_COMING
    assert _NOT_COMING in line


def test_every_new_failure_has_its_own_id_and_a_start_ends_it(
    waiting: _Waiting, restart: Callable[[], None]
) -> None:
    _wait_for_the_first_answer(waiting)
    interrupted = _listed(waiting.app)["startupFailure"]
    _run_out(waiting)
    given_up = _listed(waiting.app)["startupFailure"]
    assert given_up["operationId"] != interrupted["operationId"]
    assert given_up["failedAtMs"] >= interrupted["failedAtMs"]

    restart()
    cell = waiting.restore()
    assert _listed(waiting.app)["startupFailure"] == given_up
    waiting.exhausted = False
    waiting.downloaded.set()
    start = {"name": "foo", "harness": "claude", "cwd": waiting.workspace}
    assert waiting.app.handle("agent.start", start)["ok"] is True
    _settles(waiting, cell)
    assert "startupFailure" not in _listed(waiting.app)
    assert "error" not in _top(waiting.app)[0]


@pytest.mark.parametrize(
    ("status", "connector", "shown"),
    [
        ("offline", None, "stored"),
        ("online", None, None),
        ("offline", "its own", "its own"),
    ],
)
def test_the_stored_reason_is_for_an_offline_actor_without_another(
    status: str, connector: str | None, shown: str | None
) -> None:
    actor = "agent:op:node-1:foo"
    connectors = () if connector is None else ({"name": "foo", "running": False, "error": connector},)
    [row] = build_actor_status_snapshot(
        owner="op",
        node_id="node-1",
        connectors=connectors,
        registered_actors=(actor,),
        presence_actors=(),
        status_for_actor=lambda _actor, _online: status,
        start_failures={actor: "stored"},
    )
    assert row.get("error") == shown


@pytest.mark.parametrize(
    ("given_up", "operation"), [(False, "starting"), (True, None)]
)
def test_a_harness_that_gave_up_is_not_starting_while_its_mark_is_written(
    given_up: bool, operation: str | None
) -> None:
    record = _Record(HarnessLaunchSpec("claude", "foo", False))
    record.download_mark_coming = True
    record.restore_failed_terminal = given_up
    projection = HarnessProjection()
    projection.publish({"claude:foo": record}, 1)
    [facts] = projection.read_run_facts().values()
    assert facts.operation == operation


@pytest.mark.parametrize(
    ("row", "shown"),
    [
        ({"state": "retrying", "running": False}, _DOWNLOADING),
        ({"state": "failed", "running": False}, _INTERRUPTED),
        (
            {
                "state": "failed",
                "running": False,
                "error": "下载依赖 claude-agent-sdk 1.2.3 失败，请手动启动：没有权限",
            },
            "下载依赖 claude-agent-sdk 失败，请手动启动：没有权限",
        ),
        ({"state": None, "running": True}, None),
    ],
)
def test_the_stored_failure_gives_way_to_a_running_download_and_to_a_running_harness(
    monkeypatch: pytest.MonkeyPatch, row: dict[str, Any], shown: str | None
) -> None:
    """The row of a harness that has just come up is still stored as ``failed``."""

    monkeypatch.setattr(snapshots, "stored_start_failure", lambda *_: (_INTERRUPTED, 7))
    spec = HarnessLaunchSpec("claude", "foo", False, status="failed")
    snapshot = SimpleNamespace(
        desired=SimpleNamespace(harnesses=(spec,)),
        statuses=({"id": "claude:foo", "error": _PENDING, **row},),
    )
    failure = snapshots._download_start_failure(snapshot, SimpleNamespace(actor="foo"))
    assert (None if failure is None else failure[1]) == shown
