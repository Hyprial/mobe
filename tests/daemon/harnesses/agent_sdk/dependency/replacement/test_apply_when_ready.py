"""Settings that wait for a download are applied once it has finished (#2237).

The daemon's maintenance tick is what looks after a waiting change; the tests
call it.  Everything else is the production path: the cell document, member
reconcile, the lifecycle coordinator and the harness actor.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from mobe.core.app.composition.cells import recheck_started_members
from mobe.core.domain.cells.reconcile import CellReconcileState
from mobe.core.edge.adapters.harness.agent_sdk.interface import AgentSdkDependencyFailed
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    REFUSE_RULE,
    _cell,
    _digest,
    _member,
    _rows,
    _set_rules,
    _start,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.dependency.replacement.test_application import (
    _close_test_applications as _close_test_applications,
    _destroy,
    _Download,
    _download as _download,
    _stop,
    real_rig as real_rig,
)

_FAILED = "下载依赖 claude-agent-sdk 1.2.3 失败，请手动启动：没有权限"
_TIGHT: dict[str, list[str]] = {"allow": ["Read"], "deny": []}
_TIGHTER: dict[str, list[str]] = {"allow": [], "deny": ["Write"]}


def _state(download: _Download) -> Any:
    return download.app._cell_reconcile_coordinator.snapshot(download.cell.cell_id)


def _refused(download: _Download, **rules: list[str]) -> Any:
    """Change the policy, and wait until its restart was refused."""

    cell = _set_rules(download.app, "foo", **rules)
    wait_until(
        lambda: (found := _state(download)).effective_revision == cell.revision
        and found.state is CellReconcileState.DEGRADED,
        timeout=30.0,
    )
    download.assert_old_worker_runs()
    return cell


def _set_model(app: Any, model: str) -> None:
    runtime, agent, cell = _cell(app, "foo")
    params = {key: cell.param(key) for key in cell.params}
    members = params["cell.members"]
    members[agent.uri] = {**members[agent.uri], "model": model}
    runtime.update(cell.cell_id, params=params, expect_revision=cell.revision)


def _tick(download: _Download) -> None:
    recheck_started_members(download.app)


def _tick_until(download: _Download, reached: Callable[[], bool]) -> None:
    def tick() -> bool:
        _tick(download)
        return reached()

    wait_until(tick, timeout=30.0)


def _settled(download: _Download, seconds: float = 1.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        _tick(download)
        time.sleep(0.05)


def _applied(download: _Download, **rules: list[str]) -> None:
    """One worker runs, and it is the one that acknowledged ``rules``."""

    digest = _digest(rules["allow"], rules["deny"])
    _tick_until(
        download,
        lambda: _member(download.app, download.cell.cell_id).policy_digest == digest
        and _state(download).state is CellReconcileState.ACTIVE,
    )
    [replacement] = download.launcher.launches[download.launched:]
    assert replacement[2].last_ready["authority"]["policyDigest"] == digest
    assert replacement[2].running and not download.old.running
    [row] = _rows(download.app, "foo")
    assert row.running


@pytest.fixture(autouse=True)
def _one_worker_at_a_time(download: _Download, monkeypatch: pytest.MonkeyPatch) -> None:
    start = download.launcher.start

    def alone(spec: Any) -> Any:
        assert not [item for item in download.launcher.launches if item[2].running]
        return start(spec)

    monkeypatch.setattr(download.launcher, "start", alone)


def test_a_tighter_policy_is_applied_once_when_the_download_has_finished(
    download: _Download,
) -> None:
    _refused(download, **_TIGHT)
    _settled(download)
    download.assert_old_worker_runs()
    download.finished.set()
    _applied(download, **_TIGHT)
    _settled(download)
    assert len(download.launcher.launches) == download.launched + 1


def test_cell_show_reports_the_download_without_waiting_for_it(
    download: _Download, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare = download.launcher.prepare_start
    waits: list[float] = []
    events: list[tuple[str, dict[str, Any]]] = []
    log = download.app._log
    download.wait_limit = 20.0

    def prepare_after_check(spec: Any, wait_seconds: float, before_download: Any) -> bool:
        waits.append(wait_seconds)
        return prepare(spec, wait_seconds, before_download)

    def record(level: str, component: str, event: str, **fields: Any) -> None:
        if component == "cells":
            events.append((event, fields))
        log(level, component, event, **fields)

    def show() -> dict[str, Any]:
        return download.app.handle("agent.cell.get", {"name": "foo"})["snapshot"]

    monkeypatch.setattr(download.launcher, "prepare_start", prepare_after_check)
    monkeypatch.setattr(download.app, "_log", record)
    cell = _set_rules(download.app, "foo", **_TIGHT)
    try:
        assert download.waiting.wait(10.0)
        wait_until(lambda: "下载完成后会自动应用" in (show()["reason"] or ""))
        assert waits[0] == 0.0
        shown = show()
        assert (shown["revision"], shown["effectiveRevision"]) == (
            cell.revision, download.cell.revision,
        )
        assert not download.finished.is_set()
        download.assert_old_worker_runs()
        assert [fields["revision"] for event, fields in events
                if event == "cell.member_policy_apply_deferred"] == [cell.revision]
        assert not any(
            event == "cell.member_policy_apply_failed" or fields.get("rolledBack")
            for event, fields in events
        )
    finally:
        download.finished.set()
    _applied(download, **_TIGHT)


def test_download_finishing_before_the_wait_is_recorded_does_not_lose_the_apply(
    download: _Download, monkeypatch: pytest.MonkeyPatch
) -> None:
    follow = download.app._harnesses.follow_preparation
    saw_gap = threading.Event()

    def finish_before_registration(spec: Any) -> None:
        assert download.answered.is_set()
        download.assert_old_worker_runs()
        saw_gap.set()
        download.finished.set()
        follow(spec)

    monkeypatch.setattr(download.app._harnesses, "follow_preparation", finish_before_registration)
    _set_rules(download.app, "foo", **_TIGHT)
    _applied(download, **_TIGHT)
    assert saw_gap.is_set()
    _settled(download)
    assert len(download.launcher.launches) == download.launched + 1


def test_only_the_newest_settings_are_applied(download: _Download) -> None:
    _refused(download, **_TIGHT)
    _refused(download, **_TIGHTER)
    _settled(download, 0.3)
    download.finished.set()
    _applied(download, **_TIGHTER)
    _settled(download)
    assert len(download.launcher.launches) == download.launched + 1


def test_another_model_is_applied_too(download: _Download) -> None:
    """Waiting has not spent the one restart a member gets for settings that differ."""

    _set_model(download.app, "claude-other-model")
    wait_until(lambda: _state(download).state is CellReconcileState.DEGRADED, timeout=30.0)
    download.assert_old_worker_runs()
    _settled(download, 0.3)
    assert download.app._cell_reconcile_effects._drift_exhausted == {}
    download.finished.set()
    _tick_until(download, lambda: _state(download).state is CellReconcileState.ACTIVE)
    _settled(download)
    [replacement] = download.launcher.launches[download.launched:]
    assert replacement[0].model == "claude-other-model" and replacement[2].running


def test_a_withdrawn_change_is_not_applied(download: _Download) -> None:
    _runtime, agent, cell = _cell(download.app, "foo")
    before = cell.param("cell.members")[agent.uri]
    _refused(download, **_TIGHT)
    _set_rules(download.app, "foo", **{key: before[key] for key in ("allow", "deny") if key in before})
    wait_until(lambda: _state(download).state is CellReconcileState.ACTIVE, timeout=30.0)
    download.finished.set()
    _settled(download)
    download.assert_old_worker_runs()


def test_a_final_failure_leaves_the_old_settings_and_tries_nothing_again(
    download: _Download, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[float] = []

    def prepare(_spec: Any, wait_seconds: float, _before_download: Any) -> bool:
        asked.append(wait_seconds)
        raise AgentSdkDependencyFailed(_FAILED, "没有权限")

    _refused(download, **_TIGHT)
    monkeypatch.setattr(download.launcher, "prepare_start", prepare)
    _tick_until(download, lambda: bool(asked))
    _settled(download)
    assert asked == [0.0]
    download.assert_old_worker_runs()
    assert _state(download).state is CellReconcileState.DEGRADED

    monkeypatch.setattr(download.launcher, "prepare_start", lambda *_: False)
    _settled(download)
    download.assert_old_worker_runs()


@pytest.mark.parametrize("end", [_stop, _destroy], ids=["stop", "destroy"])
def test_nothing_is_applied_to_an_agent_that_was_ended_while_waiting(
    download: _Download, end: Callable[[Any], None]
) -> None:
    _refused(download, **_TIGHT)
    end(download.app)
    download.finished.set()
    _settled(download)
    assert len(download.launcher.launches) == download.launched
    assert _rows(download.app, "foo") == []


@pytest.mark.parametrize("end", [_stop, _destroy], ids=["stop", "destroy"])
def test_ending_the_agent_wins_over_a_change_that_is_about_to_be_applied(
    download: _Download, monkeypatch: pytest.MonkeyPatch, end: Callable[[Any], None]
) -> None:
    _refused(download, **_TIGHT)
    client = download.app._harnesses
    prepare = client.prepare_replacement
    reached, go_on = threading.Event(), threading.Event()

    def held(spec: Any, **options: Any) -> str | None:
        reached.set()
        assert go_on.wait(30.0)
        return prepare(spec, **options)

    monkeypatch.setattr(client, "prepare_replacement", held)
    download.finished.set()
    _tick_until(download, reached.is_set)
    end(download.app)
    go_on.set()
    _settled(download)
    assert len(download.launcher.launches) == download.launched
    assert _rows(download.app, "foo") == [] and not download.old.running


def test_an_apply_that_fails_after_the_download_is_rolled_back(download: _Download) -> None:
    _refused(download, allow=["Read", REFUSE_RULE], deny=[])
    download.finished.set()
    _tick_until(download, lambda: len(download.launcher.launches) == download.launched + 2)
    wait_until(lambda: _state(download).state is CellReconcileState.DEGRADED, timeout=30.0)
    _settled(download)
    refused, restored = download.launcher.launches[download.launched:]
    assert REFUSE_RULE in refused[1]["allowedTools"] and not refused[2].running
    assert restored[2].running and restored[2].last_ready["authority"]["policyDigest"] == (
        download.old.last_ready["authority"]["policyDigest"]
    )


def test_stopping_and_starting_applies_the_settings_and_ends_the_failure(
    download: _Download,
) -> None:
    _refused(download, **_TIGHT)
    _stop(download.app)
    download.finished.set()
    _start(download.app)
    _applied(download, **_TIGHT)
    _settled(download)
    assert len(download.launcher.launches) == download.launched + 1


def test_a_start_by_the_user_at_the_same_time_leaves_one_worker_with_the_new_settings(
    download: _Download,
) -> None:
    _refused(download, **_TIGHT)
    download.waiting.clear()
    caller, refusals = download.start_in_background()
    download.finished.set()
    while caller.is_alive():
        _tick(download)
        time.sleep(0.02)
    caller.join()
    _tick_until(download, lambda: _state(download).state is CellReconcileState.ACTIVE)
    _settled(download)
    assert [getattr(error, "code", None) for error in refusals] in ([], ["HARNESS_START_SUPERSEDED"])
    assert _member(download.app, download.cell.cell_id).policy_digest == _digest(
        _TIGHT["allow"], _TIGHT["deny"]
    )
    [running] = [item for item in download.launcher.launches if item[2].running]
    assert running[1] == {"allowedTools": ["Read"]}


def test_a_crash_while_waiting_brings_up_the_new_settings_only_once(
    download: _Download,
) -> None:
    _refused(download, **_TIGHT)
    download.finished.set()
    download.old.running = False

    def replaced() -> bool:
        download.app._harnesses.reconcile()
        return (
            len(download.launcher.launches) > download.launched
            and _state(download).state is CellReconcileState.ACTIVE
        )

    _tick_until(download, replaced)
    _applied(download, **_TIGHT)
    _settled(download)
    assert len(download.launcher.launches) == download.launched + 1
