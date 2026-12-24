"""An own-member restart keeps the agent's launch intent (I6-5 critic V3 P1-1).

Through the production lifecycle coordinator: a reconcile restart stops the
harness without removing its desired-state row, so a start that fails in the
window, or a daemon killed there, leaves a ``running`` row that boot restore
relaunches.
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
import shutil
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.composition.cells import close_cell_runtime
from mobe.core.app.composition.events import CorrelatedDomainEvents
from mobe.core.app.composition.harness_ports import HarnessPortClient
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness.actor import HarnessRuntimeActor
from mobe.core.runtime.ports.interface import SdkDownloadPending, SdkNotDownloadedError
from mobe.kernel import HarnessLaunchSpec, StateDatabase
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _cell,
    _digest,
    _Launcher,
    _member,
    _rows,
    _set_rules,
    _start,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _manager_healthy,
    _started_with_template,
    _start_without_cell_policy,
    _template_rules,
    real_rig as real_rig,
)
from tests.daemon.application.composition.composition.test_final_composition_lifecycle import (
    _Inbox,
    _LocalDelivery,
    _Transport,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
    application,
)

_EXTRA_DENY = "Bash(mobe agent stop:*)"


def _durable_rows(app: Any) -> list[Any]:
    state_db = StateDatabase(Path(app.state_dir) / "lifecycle-operations.sqlite3")
    store = DesiredStateStore(Path(app.state_dir) / "desired-state.json", state_db=state_db)
    return [spec for spec in store.load().harnesses if spec.name == "foo"]


def _copy_restart_state(state_db: StateDatabase, home: Path) -> None:
    database = state_db.path
    database_files = {database.name, f"{database.name}-wal", f"{database.name}-shm"}
    ignore_ephemeral = shutil.ignore_patterns("*.sock", "*.lock", "*.lease")

    def ignore(directory: str, names: list[str]) -> set[str]:
        ignored = ignore_ephemeral(directory, names)
        if Path(directory) == database.parent:
            ignored.update(database_files.intersection(names))
        return ignored

    shutil.copytree(database.parent, home, dirs_exist_ok=True, ignore=ignore)
    with state_db.read() as reader, closing(sqlite3.connect(home / database.name)) as writer:
        reader.backup(writer)


def _break(launcher: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    start = launcher.start
    broken = {"on": True}

    def failing(spec: Any) -> Any:
        if broken["on"]:
            raise RuntimeError("spawn failed")
        return start(spec)

    monkeypatch.setattr(launcher, "start", failing)
    return broken


def _restored(app: Any, launcher: Any) -> None:
    launches = len(launcher.launches)
    app._restore_harnesses()
    wait_until(lambda: len(_rows(app, "foo")) == 1 and _rows(app, "foo")[0].running,
               timeout=15.0)
    assert len(launcher.launches) == launches + 1


def _keeps_intent_after_failed_restart(app: Any, launcher: Any, broken: dict[str, bool],
                                       cell_id: str) -> None:
    wait_until(lambda: (member := _member(app, cell_id)) is not None
               and member.last_error is not None, timeout=30.0)
    assert not any(row.running for row in _rows(app, "foo"))
    rows = _durable_rows(app)
    assert len(rows) == 1 and rows[0].status == "running", rows
    broken["on"] = False
    _restored(app, launcher)


def test_a_policy_restart_whose_starts_fail_keeps_a_restorable_launch_intent(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher = real_rig
    cell = _started_with_template(app)
    allow, deny = _template_rules()
    broken = _break(launcher, monkeypatch)
    _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    _keeps_intent_after_failed_restart(app, launcher, broken, cell.cell_id)


@pytest.mark.parametrize("first_ensure", [False, True])
def test_a_restart_without_the_sdk_records_the_whole_command(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch, first_ensure: bool
) -> None:
    """The reason stays whole and alone on its line."""

    app, launcher = real_rig
    if first_ensure:
        _start_without_cell_policy(app, monkeypatch)
    else:
        cell_id = _started_with_template(app).cell_id
    text = f"{SdkNotDownloadedError.MARK}：{'x' * 600}"

    def failing(_spec: Any) -> Any:
        raise SdkNotDownloadedError(text)

    monkeypatch.setattr(launcher, "start", failing)
    if first_ensure:
        cell_id = _cell(app, "foo")[2].cell_id
    else:
        allow, deny = _template_rules()
        _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    wait_until(lambda: (member := _member(app, cell_id)) is not None
               and member.last_error is not None, timeout=30.0)
    assert _member(app, cell_id).last_error.splitlines()[0] == text


def _downloading(launcher: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list[Any]]:
    """Starts wait until ``running`` of the returned download is cleared; the list holds what was started."""

    start, asked = launcher.start, []
    download = SimpleNamespace(running=True, failure=None)

    def waiting(spec: Any) -> Any:
        asked.append(spec)
        if download.running:
            raise SdkDownloadPending(download)
        return start(spec)

    monkeypatch.setattr(launcher, "start", waiting)
    return download, asked


def _reconciled_until(app: Any, reached: Any) -> None:
    """Run the periodic reconcile of the daemon until ``reached``."""

    def tick() -> bool:
        app._harnesses.reconcile()
        return bool(reached())

    wait_until(tick, timeout=30.0)


def _waits(app: Any, cell_id: str) -> None:
    wait_until(lambda: (member := _member(app, cell_id)) is not None
               and (member.last_error or "").startswith(SdkDownloadPending.MARK), timeout=30.0)


@pytest.mark.parametrize("failure", [None, f"{SdkNotDownloadedError.MARK}：下载超时。请检查网络后手动启动"],
                         ids=["downloaded", "failed"])
def test_the_cell_follows_an_agent_that_waited_for_the_sdk(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    app, launcher = real_rig
    download, asked = _downloading(launcher, monkeypatch)
    _start(app)
    cell = _cell(app, "foo")[2]
    _waits(app, cell.cell_id)
    assert len(asked) == 1
    rows = _durable_rows(app)
    assert len(rows) == 1 and rows[0].status == "running", rows

    download.failure, download.running = failure, False

    if failure is None:
        _reconciled_until(app, lambda: (member := _member(app, cell.cell_id)).last_error is None
                          and member.admitting_work)
        assert [row.running for row in _rows(app, "foo")] == [True]
        assert len(launcher.launches) == 1
    else:
        _reconciled_until(app, lambda: _member(app, cell.cell_id).last_error in (failure, "member-held"))
        assert [row.error for row in _rows(app, "foo")] == [failure]
        allow, deny = _template_rules()
        _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
        assert len(asked) == 1
        _start(app)
        _reconciled_until(app, lambda: (member := _member(app, cell.cell_id)).admitting_work
                          and member.policy_digest == _digest(allow, [*deny, _EXTRA_DENY]))
    _manager_healthy(app)


def test_a_member_removed_while_it_waits_for_the_sdk_does_not_start(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher = real_rig
    download, asked = _downloading(launcher, monkeypatch)
    _start(app)
    runtime, _agent, cell = _cell(app, "foo")
    _waits(app, cell.cell_id)

    params = {key: cell.param(key) for key in cell.params if key not in {"cell.members", "cell.entry"}}
    runtime.update(cell.cell_id, members=(), params=params, expect_revision=cell.revision)
    wait_until(lambda: _rows(app, "foo") == [], timeout=30.0)
    download.running = False
    for _ in range(3):
        app._harnesses.reconcile()

    assert len(asked) == 1
    assert launcher.launches == []
    assert _rows(app, "foo") == []
    _manager_healthy(app)


def test_a_policy_changed_while_the_sdk_is_missing_starts_once_with_the_new_rules(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher = real_rig
    cell = _started_with_template(app)
    launched = len(launcher.launches)
    download, asked = _downloading(launcher, monkeypatch)
    allow, deny = _template_rules()
    _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    _waits(app, cell.cell_id)
    assert len(asked) == 1

    download.running = False
    _reconciled_until(app, lambda: (member := _member(app, cell.cell_id)).admitting_work
                      and member.policy_digest == _digest(allow, [*deny, _EXTRA_DENY]))

    assert len(launcher.launches) == launched + 1
    assert launcher.launches[-1][1]["disallowedTools"] == [*deny, _EXTRA_DENY]
    _manager_healthy(app)


def _started_unsettled(app: Any, launcher: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, HarnessLaunchSpec]:
    """A member that started by itself after the download, before the next reconcile took it over."""

    client, download = app._harnesses, _downloading(launcher, monkeypatch)[0]
    app.handle("agent.create", {"name": "worker"})
    spec = HarnessLaunchSpec("pi", "worker", True, member="helper", cwd=app.test_workspace)
    client.start(spec)
    assert launcher.launches == []
    download.running = False
    client.reconcile()
    wait_until(lambda: client.actor._records["pi:helper"].completed_start is not None, timeout=10.0)
    return client, spec


def _running(launcher: Any) -> list[Any]:
    return [process for _spec, _options, process in launcher.launches if process.running]


@pytest.mark.parametrize("model", [None, "another-model"], ids=["same", "changed"])
def test_a_start_before_the_reconcile_after_the_download_leaves_one_program(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch, model: str | None
) -> None:
    app, launcher = real_rig
    client, spec = _started_unsettled(app, launcher, monkeypatch)
    assert len(_running(launcher)) == 1

    client.start(replace(spec, model=model))
    client.reconcile()

    wait_until(lambda: len(_running(launcher)) == 1, timeout=10.0)
    assert client.actor._records["pi:helper"].process.running
    assert launcher.launches[-1][0].model == model


def test_a_stop_before_the_reconcile_after_the_download_leaves_no_program(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher = real_rig
    client, _spec = _started_unsettled(app, launcher, monkeypatch)
    assert len(_running(launcher)) == 1

    client.remove("pi", "worker", "helper")
    client.reconcile()

    wait_until(lambda: _running(launcher) == [], timeout=10.0)
    assert client.actor.read_harness("pi:helper") is None
    assert len(launcher.launches) == 1


def test_a_first_compose_ensure_whose_starts_fail_keeps_a_restorable_launch_intent(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher = real_rig
    _start_without_cell_policy(app, monkeypatch)
    broken = _break(launcher, monkeypatch)
    cell = _cell(app, "foo")[2]
    _keeps_intent_after_failed_restart(app, launcher, broken, cell.cell_id)


def test_a_daemon_killed_between_the_stop_and_the_start_restores_the_agent(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    app, launcher = real_rig
    _started_with_template(app)
    allow, deny = _template_rules()
    entered = threading.Event()
    release = threading.Event()
    seen: dict[str, list[Any]] = {}

    def blocked(_spec: Any) -> Any:
        seen["rows"] = _durable_rows(app)
        entered.set()
        release.wait(30.0)
        raise RuntimeError("daemon killed")

    process = launcher.launches[-1][2]
    stop = process.stop

    def observed_stop() -> None:
        seen["at_stop"] = _durable_rows(app)
        stop()

    monkeypatch.setattr(process, "stop", observed_stop)
    monkeypatch.setattr(launcher, "start", blocked)
    _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    assert entered.wait(30.0)
    try:
        assert [row.status for row in seen["at_stop"]] == ["running"]
        assert [row.status for row in seen["rows"]] == ["running"]
        home = tmp_path_factory.mktemp("killed-home")
        _copy_restart_state(app.state_db, home)
    finally:
        release.set()
    booted, relauncher, close = _boot(home, monkeypatch)
    try:
        _manager_healthy(booted)
        assert [row.status for row in _durable_rows(booted)] == ["running"]
        _restored(booted, relauncher)
        assert relauncher.launches[-1][0].name == "foo"
        _manager_healthy(booted)
    finally:
        close()


def _boot(home: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, _Launcher, Any]:
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    app = application(home)
    app._expire_previous_generation_lifecycle_state()
    launcher = _Launcher(app)
    events = CorrelatedDomainEvents()
    actor = HarnessRuntimeActor(launcher, event_sink=events, desired_state=app.desired_state, actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    client = HarnessPortClient(actor, events)
    app._harnesses = client  # type: ignore[assignment]
    app._lifecycle_manager = None  # type: ignore[assignment]
    app._start_lifecycle_manager(
        transport=_Transport(), inbox=_Inbox(), local_delivery=_LocalDelivery(), harnesses=client,
    )
    app._restore_done.set()

    def close() -> None:
        close_cell_runtime(app)
        if app in _TEST_APPLICATIONS:
            _TEST_APPLICATIONS.remove(app)
        app._close()
        app._close_home_lease()
        events.close()

    return app, launcher, close


def test_an_operator_stop_still_drops_the_intent_and_a_later_edit_does_not_resurrect_it(
    real_rig: Any,
) -> None:
    app, launcher = real_rig
    cell = _started_with_template(app)
    allow, deny = _template_rules()
    assert app.handle("agent.stop", {"name": "foo"})["ok"] is True
    assert _durable_rows(app) == []
    launches = len(launcher.launches)
    _set_rules(app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
    wait_until(lambda: (member := _member(app, cell.cell_id)) is not None
               and "missing-local-facts" in (member.last_error or ""), timeout=30.0)
    assert len(launcher.launches) == launches
    assert _durable_rows(app) == []
    _manager_healthy(app)
