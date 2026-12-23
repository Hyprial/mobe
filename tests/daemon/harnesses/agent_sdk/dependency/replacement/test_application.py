"""Starting a running Agent anew while its SDK is still downloaded (#2279).

Production lifecycle coordinator, journal and desired state around the harness
actor: what the daemon has stored keeps describing the worker that runs.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.reconcile import CellReconcileState
from mobe.core.edge.adapters.harness.agent_sdk.interface import AgentSdkDependencyPending
from mobe.kernel import DaemonRequestError, StateDatabase
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _digest,
    _member,
    _rows,
    _set_rules,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _manager_healthy,
    _shut_down,
    _started_with_template,
    _template_rules,
    real_rig as real_rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _boot,
    _durable_rows,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

_PENDING = "正在下载依赖 claude-agent-sdk 1.2.3，完成后自动启动"
_BY_HAND = "正在下载依赖 claude-agent-sdk 1.2.3，请在完成后再次启动"


class _Download:
    """One running Agent, and an SDK download that lasts until ``finish``."""

    def __init__(self, rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.app, self.launcher = rig
        self.cell = _started_with_template(self.app)
        self.old = self.launcher.launches[-1][2]
        self.launched = len(self.launcher.launches)
        self.waiting = threading.Event()
        self.answered = threading.Event()
        self.finished = threading.Event()
        self.wait_limit = 0.2
        self.stored = self._stored()
        monkeypatch.setattr(self.launcher, "prepare_start", self._prepare, raising=False)

    def _prepare(self, _spec: Any, wait_seconds: float, _before_download: Any) -> bool:
        self.waiting.set()
        try:
            if self.finished.wait(min(wait_seconds, self.wait_limit)):
                return True
            raise AgentSdkDependencyPending(_PENDING, _BY_HAND)
        finally:
            self.answered.set()

    def _stored(self) -> tuple[object, ...]:
        [row] = _durable_rows(self.app)
        binding = self.app._agent_liveness.binding(self.app.agents.require("foo").uri)
        journal = StateDatabase(Path(self.app.state_dir) / "lifecycle-operations.sqlite3")
        with journal.read() as reader:
            operations = reader.execute("SELECT operation_id FROM lifecycle_operations").fetchall()
        starts = {name for [name] in operations if not name.startswith("cell-reconcile:")}
        return (row, binding, starts)

    def start(self, **changes: object) -> Any:
        params = {
            "provider": "claude", "name": "foo", "cwd": self.app.test_workspace, "headless": True,
        }
        return self.app._ipc_lifecycle_start("lifecycle.start", {**params, **changes})

    def start_in_background(self) -> tuple[threading.Thread, list[BaseException]]:
        self.wait_limit = 20.0
        refusals: list[BaseException] = []

        def start() -> None:
            try:
                self.start(model="claude-other-model")
            except BaseException as error:  # noqa: BLE001 - recorded for the assertion
                refusals.append(error)

        caller = threading.Thread(target=start)
        caller.start()
        assert self.waiting.wait(20.0)
        return caller, refusals

    def assert_old_worker_runs(self) -> None:
        assert self.old.running and len(self.launcher.launches) == self.launched
        [row] = _rows(self.app, "foo")
        assert row.running and row.harness_id == "claude:foo"
        assert self._stored() == self.stored
        assert self.app._harnesses.drain_failed_events() == ()
        _manager_healthy(self.app)

    def finish_late(self) -> None:
        self.finished.set()
        assert self.answered.wait(20.0)
        for _ in range(10):
            self.app._harnesses.reconcile()


@pytest.fixture(name="download")
def _download(real_rig: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Download]:
    download = _Download(real_rig, monkeypatch)
    yield download
    download.finished.set()


def _stop(app: Any) -> None:
    assert app.handle("agent.stop", {"name": "foo"})["ok"] is True


def _destroy(app: Any) -> None:
    preview = app.handle("agent.destroy.preview", {"name": "foo"})
    assert app.handle("agent.destroy", {"operationId": preview["operationId"]})["ok"] is True


@pytest.mark.parametrize(
    "changes",
    [{"model": "claude-other-model"}, {"headless": False}],
    ids=["other-model", "other-runtime"],
)
def test_a_deferred_replacement_leaves_the_worker_and_its_state(
    download: _Download, monkeypatch: pytest.MonkeyPatch, changes: dict[str, object]
) -> None:
    with pytest.raises(DaemonRequestError) as refusal:
        download.start(**changes)
    assert refusal.value.code == "HARNESS_START_FAILED"
    assert str(refusal.value) == _BY_HAND
    assert not refusal.value.deferred_start
    download.assert_old_worker_runs()
    download.finish_late()
    download.assert_old_worker_runs()

    [stored] = _durable_rows(download.app)
    app, launcher, close = _boot(_shut_down(download.app), monkeypatch)
    try:
        app._restore_harnesses()
        assert [spec.model for spec, _options, _process in launcher.launches] == [stored.model]
        assert [spec.headless for spec, _options, _process in launcher.launches] == [
            stored.headless
        ]
        assert _rows(app, "foo")[0].running
    finally:
        close()


@pytest.mark.parametrize("end", [_stop, _destroy], ids=["stop", "destroy"])
def test_the_old_worker_can_be_ended_after_a_deferred_replacement(
    download: _Download, end: Callable[[Any], None]
) -> None:
    with pytest.raises(DaemonRequestError):
        download.start(model="claude-other-model")
    download.assert_old_worker_runs()
    end(download.app)
    assert not download.old.running
    assert _rows(download.app, "foo") == [] and _durable_rows(download.app) == []


@pytest.mark.parametrize("end", [_stop, _destroy], ids=["stop", "destroy"])
def test_the_old_worker_can_be_ended_while_its_replacement_waits(
    download: _Download, end: Callable[[Any], None]
) -> None:
    caller, refusals = download.start_in_background()
    download.assert_old_worker_runs()
    end(download.app)
    assert not download.finished.is_set() and not download.old.running
    caller.join(20.0)
    assert [getattr(error, "code", None) for error in refusals] == ["HARNESS_START_SUPERSEDED"]
    download.finish_late()
    assert len(download.launcher.launches) == download.launched
    assert _rows(download.app, "foo") == [] and _durable_rows(download.app) == []


def test_a_destroyed_worker_is_stopped_before_its_home_goes(
    download: _Download, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = Path(download.app._agent_registry.home_receipt("foo").path)
    seen: list[bool] = []
    stop = download.old.stop

    def stopping() -> None:
        seen.append(home.is_dir())
        stop()

    monkeypatch.setattr(download.old, "stop", stopping)
    caller, _refusals = download.start_in_background()
    _destroy(download.app)
    caller.join(20.0)
    assert seen == [True]
    assert not home.exists()


def test_a_ready_dependency_replaces_the_worker_once(download: _Download) -> None:
    caller, refusals = download.start_in_background()
    download.assert_old_worker_runs()
    download.finished.set()
    caller.join(60.0)
    assert refusals == [] and not download.old.running
    [replacement] = download.launcher.launches[download.launched:]
    assert replacement[0].model == "claude-other-model" and replacement[2].running
    [stored] = _durable_rows(download.app)
    assert (stored.model, stored.status) == ("claude-other-model", "running")


def test_a_start_picks_up_the_session_that_the_old_worker_learned_meanwhile(
    download: _Download,
) -> None:
    caller, refusals = download.start_in_background()
    download.old.session_ref = "sess-learned"
    download.app._harnesses.reconcile_session_refs()
    uri = download.app.agents.require("foo").uri
    download.app._agent_liveness.release(uri)
    download.app._agent_liveness.bind(
        uri, harness="claude", runtime="headless", session_id="sess-learned",
    )
    download.finished.set()
    caller.join(60.0)
    assert refusals == []
    assert download.launcher.launches[-1][0].session_ref == "sess-learned"


def test_a_policy_restart_waits_with_the_old_worker_running(download: _Download) -> None:
    allow, deny = _template_rules()
    app = download.app
    revised = _set_rules(app, "foo", allow=allow, deny=[*deny, "Bash(mobe agent stop:*)"])
    wait_until(
        lambda: app._cell_reconcile_coordinator.snapshot(revised.cell_id).state
        is CellReconcileState.DEGRADED,
        timeout=30.0,
    )
    member = _member(app, download.cell.cell_id)
    assert member.running is True and member.policy_digest == _digest(allow, deny)
    assert _BY_HAND in member.last_error
    download.assert_old_worker_runs()
    download.finish_late()
    download.assert_old_worker_runs()
