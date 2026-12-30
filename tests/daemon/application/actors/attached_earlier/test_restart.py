"""#2992: Agents an earlier version registered with ``mobe agent attach``.

Each case writes the record and the cell as that version left them, then opens
the same home again as this version does after an upgrade.  The Agent keeps its
name, id, address and cell; nothing starts it but the user.  The first start
works like any other Agent's and only then is the cell brought up to date.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.model_binding import facts as binding_facts
from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts
from mobe.core.domain.cells.interface import begin_supervision
from mobe.core.domain.cells.model import CellMember
from mobe.core.domain.cells.reconcile import CellReconcileState
from mobe.core.runtime.agent.interface import logical_configuration
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import _cell, _rows
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _manager_healthy,
    _shut_down,
    real_rig as real_rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import _boot, _durable_rows
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from tests.support.members.model_binding import MODEL
from tests.support.restore_round import restore_harnesses

NAME = "foo"


def _as_left_by_the_earlier_version(app: Any, attached: bool) -> tuple[Any, Any]:
    app.agents.create(NAME, capabilities={"custody": "external", "attached": attached})
    runtime, agent, cell = _cell(app, NAME)
    params = {key: cell.param(key) for key in cell.params}
    old = runtime.update(
        cell.cell_id,
        members=(CellMember(agent.uri, "harness"),) if attached else (),
        params={**params, "agent.custody": "external", "threads.policy": {"k": 1}},
        expect_revision=cell.revision,
    )
    return agent, old


def _start(app: Any, workspace: str) -> None:
    assert app.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace})["ok"] is True


def _repaired(cell: Any, agent: Any) -> bool:
    return (cell.members == (CellMember(agent.uri, "harness"),) and "agent.custody" not in cell.params
            and cell.param("threads.policy") == {"k": 1})


@pytest.mark.parametrize("attached", [True, False], ids=["attached", "detached"])
def test_an_upgrade_keeps_the_agent_and_waits_for_the_user_to_start_it(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch, attached: bool
) -> None:
    app, _launcher = real_rig
    workspace = app.test_workspace
    before, old = _as_left_by_the_earlier_version(app, attached)

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        runtime, agent, cell = _cell(booted, NAME)
        assert (agent.uri, agent.agent_id, agent.entity_token) == (before.uri, before.agent_id, before.entity_token)
        assert dict(agent.capabilities) == dict(before.capabilities)
        assert (cell.cell_id, cell.revision, cell.members) == (old.cell_id, old.revision, old.members)
        assert cell.param("agent.custody") == "external"

        booted._cell_reconcile_coordinator.on_index((cell,))
        wait_until(
            lambda: (snapshot := booted._cell_reconcile_coordinator.snapshot(cell.cell_id)) is not None
            and snapshot.effective_revision == cell.revision
            and snapshot.state is CellReconcileState.EMPTY,
            timeout=30.0,
        )
        assert AppLocalMemberFacts(booted).facts_for(agent.agent_id, agent.uri) is None
        assert launcher.launches == [] and _durable_rows(booted) == [] and _rows(booted, NAME) == []

        with pytest.raises(DaemonRequestError) as unselected:
            booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace})
        assert unselected.value.code == ipc_errors.MODEL_CONFIGURATION_INCOMPLETE
        assert dict(booted.agents.get(NAME).capabilities) == dict(before.capabilities)
        assert runtime.lookup(cell.cell_id) == old
        assert booted.desired_state.load().model_bindings == ()
        assert launcher.launches == [] and _durable_rows(booted) == []

        saved_provider = booted.model_provider
        booted.model_provider = SimpleNamespace(list_models=lambda: ())
        with pytest.raises(DaemonRequestError) as no_models:
            booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace, "model": MODEL})
        assert no_models.value.code == ipc_errors.TARGET_NOT_FOUND
        assert (no_models.value.data or {}).get("problem") == "no-models"
        assert dict(booted.agents.get(NAME).capabilities) == dict(before.capabilities)
        assert runtime.lookup(cell.cell_id) == old
        assert booted.desired_state.load().model_bindings == ()
        assert launcher.launches == [] and _durable_rows(booted) == []
        booted.model_provider = saved_provider

        assert booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace, "model": MODEL})["ok"] is True
        assert len(launcher.launches) == 1
        agent = booted.agents.get(NAME)
        assert (agent.uri, agent.agent_id) == (before.uri, before.agent_id)
        assert dict(agent.capabilities)["custody"] == "daemon"
        wait_until(lambda: _repaired(runtime.lookup(cell.cell_id), agent), timeout=30.0)
        receipt = booted._agent_registry.home_receipt(NAME)
        assert receipt.entity_token == before.entity_token and Path(receipt.path).is_dir()
        _manager_healthy(booted)
    finally:
        close()


def test_a_launch_left_running_is_not_started_again_by_a_restart(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    workspace = app.test_workspace
    assert app.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace, "model": MODEL})["ok"] is True
    agent = app.agents.get(NAME)
    assert app.agents.compare_and_swap(
        agent, replace(agent, capabilities={"custody": "external", "attached": True}))

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        _cell(booted, NAME)
        assert [row.status for row in _durable_rows(booted)] == ["running"]
        booted._seed_agent_bindings()
        assert booted._agent_liveness.binding(agent.uri) is None
        restore_harnesses(booted)
        assert booted._wake_dormant_agent(agent.uri, reason="message") is False
        assert launcher.launches == []

        _start(booted, workspace)
        assert len(launcher.launches) == 1
    finally:
        close()


def test_a_first_start_cut_short_before_the_cell_was_written_is_finished_by_the_next_boot(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    before, old = _as_left_by_the_earlier_version(app, False)
    app._agent_cells_detach()
    assert begin_supervision(app.agents, app.agents.get(NAME)) is True
    assert app._cell_runtime.lookup(old.cell_id) == old

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        _runtime, agent, cell = _cell(booted, NAME)
        assert agent.agent_id == before.agent_id and _repaired(cell, agent)
        assert launcher.launches == []
    finally:
        close()


def test_a_saved_model_choice_does_not_start_it_either(real_rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A saved model alone is enough to launch an ordinary Agent's member; not this one's."""

    app, _launcher = real_rig
    asked: list[str] = []

    def launch_row(_app: Any, agent: Any, _member: str, row: Any) -> Any:
        asked.append(agent.actor)
        return row

    monkeypatch.setattr(binding_facts, "launch_row", launch_row)
    ordinary = app.agents.create("plain")
    earlier, _cell_before = _as_left_by_the_earlier_version(app, True)
    facts = AppLocalMemberFacts(app)
    asked.clear()

    for agent in (ordinary, earlier):
        assert facts.facts_for(agent.agent_id, agent.uri) is None
    assert asked == ["plain"]


@pytest.mark.parametrize("attached", [True, False], ids=["attached", "detached"])
def test_a_failed_first_start_keeps_daemon_custody_leaves_agent_stopped_and_retries_cleanly(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch, attached: bool
) -> None:
    app, _launcher = real_rig
    workspace = app.test_workspace
    before, _old = _as_left_by_the_earlier_version(app, attached)

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        runtime, _agent, cell = _cell(booted, NAME)
        real_start = booted._ipc_lifecycle_start

        def fail_once(*_args: Any, **_kwargs: Any) -> Any:
            raise DaemonRequestError(ipc_errors.DAEMON_ERROR, "simulated launch failure")

        monkeypatch.setattr(booted, "_ipc_lifecycle_start", fail_once)
        with pytest.raises(DaemonRequestError) as unselected:
            booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace})
        assert unselected.value.code == ipc_errors.MODEL_CONFIGURATION_INCOMPLETE
        assert dict(booted.agents.get(NAME).capabilities) == dict(before.capabilities)
        assert runtime.lookup(cell.cell_id) == _old
        assert booted.desired_state.load().model_bindings == ()

        with pytest.raises(DaemonRequestError) as refused:
            booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace, "model": MODEL})
        assert refused.value.code == ipc_errors.DAEMON_ERROR

        after_fail = booted.agents.get(NAME)
        assert (after_fail.uri, after_fail.agent_id, after_fail.entity_token) == (
            before.uri, before.agent_id, before.entity_token
        )
        assert dict(after_fail.capabilities)["custody"] == "daemon"
        assert "attached" not in after_fail.capabilities
        assert launcher.launches == [] and _durable_rows(booted) == [] and _rows(booted, NAME) == []
        wait_until(lambda: _repaired(runtime.lookup(cell.cell_id), after_fail), timeout=30.0)

        monkeypatch.setattr(booted, "_ipc_lifecycle_start", real_start)
        _start(booted, workspace)
        assert len(launcher.launches) == 1
        after_retry = booted.agents.get(NAME)
        assert (after_retry.uri, after_retry.agent_id, after_retry.entity_token) == (
            before.uri, before.agent_id, before.entity_token
        )
        assert dict(after_retry.capabilities)["custody"] == "daemon"
        _manager_healthy(booted)
    finally:
        close()


def test_logical_non_jev_magpie_preflight_refusal_keeps_attached_earlier_unchanged_until_pass(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    workspace = app.test_workspace
    before, old = _as_left_by_the_earlier_version(app, True)

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        runtime, _agent, cell = _cell(booted, NAME)
        monkeypatch.setattr(
            "mobe.core.app.application.model_binding.admission.validate_cell",
            lambda *_args: None,
        )
        selection = {"model": "group/work", "harness": "claude"}
        configuration = logical_configuration(before.uri, selection).to_json()
        store = booted.desired_state.model_binding_store
        prepared = store.prepare(before.agent_id, before.uri, "op-1", 0, configuration)
        store.finalize(before.agent_id, before.uri, "op-1", prepared.request_digest, 0)

        booted.model_provider = SimpleNamespace(list_models=lambda: ())
        with pytest.raises(DaemonRequestError) as refused:
            booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace})
        assert refused.value.code == ipc_errors.TARGET_NOT_FOUND
        assert (refused.value.data or {}).get("problem") == "no-models"

        after_refusal = booted.agents.get(NAME)
        assert (after_refusal.uri, after_refusal.agent_id, after_refusal.entity_token) == (
            before.uri, before.agent_id, before.entity_token
        )
        assert dict(after_refusal.capabilities) == {"custody": "external", "attached": True}
        assert runtime.lookup(cell.cell_id) == old
        assert launcher.launches == [] and _durable_rows(booted) == [] and _rows(booted, NAME) == []

        booted.model_provider = SimpleNamespace(list_models=lambda: ("group/work",))
        _start(booted, workspace)
        assert len(launcher.launches) == 1
        after_pass = booted.agents.get(NAME)
        assert (after_pass.uri, after_pass.agent_id, after_pass.entity_token) == (
            before.uri, before.agent_id, before.entity_token
        )
        assert dict(after_pass.capabilities)["custody"] == "daemon"
        assert "attached" not in after_pass.capabilities
        wait_until(lambda: _repaired(runtime.lookup(cell.cell_id), after_pass), timeout=30.0)
        _manager_healthy(booted)
    finally:
        close()


def test_public_model_configure_refuses_detached_attached_earlier_without_mutation(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    before, old = _as_left_by_the_earlier_version(app, False)

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        runtime, _agent, cell = _cell(booted, NAME)
        with pytest.raises(DaemonRequestError) as refused:
            booted.handle(
                "agent.model.configure",
                {
                    "name": NAME,
                    "operationId": "op-public-detached",
                    "expectedBindingRevision": 0,
                    "expectedCellRevision": old.revision,
                    "configuration": {"harness": "claude", "model": MODEL},
                },
                _trusted_message_origin="ipc",
            )
        assert refused.value.code == ipc_errors.MODEL_CONFIGURATION_CONFLICT
        assert (refused.value.data or {}).get("reason") == "cell-intent-mismatch"
        after = booted.agents.get(NAME)
        assert (after.uri, after.agent_id, after.entity_token) == (
            before.uri, before.agent_id, before.entity_token
        )
        assert dict(after.capabilities) == {"custody": "external", "attached": False}
        assert runtime.lookup(cell.cell_id) == old
        assert booted.desired_state.load().model_bindings == ()
        assert launcher.launches == [] and _durable_rows(booted) == []
    finally:
        close()


def test_detached_first_start_finalize_failure_compensates_intent_and_retries_cleanly(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    workspace = app.test_workspace
    before, _old = _as_left_by_the_earlier_version(app, False)

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        runtime, _agent, cell = _cell(booted, NAME)
        store = booted.desired_state.model_binding_store
        real_finalize = store.finalize

        def fail_finalize(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError("simulated finalize failure")

        monkeypatch.setattr(store, "finalize", fail_finalize)
        with pytest.raises(DaemonRequestError) as failed:
            booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace, "model": MODEL})
        assert failed.value.code == ipc_errors.MODEL_CONFIGURATION_INCOMPLETE
        assert (failed.value.data or {}).get("reason") == "state-unreadable"

        after_fail = booted.agents.get(NAME)
        assert (after_fail.uri, after_fail.agent_id, after_fail.entity_token) == (
            before.uri, before.agent_id, before.entity_token
        )
        assert dict(after_fail.capabilities)["custody"] == "daemon"
        assert "attached" not in after_fail.capabilities
        repaired = runtime.lookup(cell.cell_id)
        assert _repaired(repaired, after_fail)
        member_after_fail = (repaired.param("cell.members") or {}).get(after_fail.uri, {})
        assert member_after_fail.get("kind") == "claude" and member_after_fail.get("model") == MODEL
        pending = store.status(after_fail.agent_id, after_fail.uri).pending
        assert pending is not None and store.status(after_fail.agent_id, after_fail.uri).binding is None

        cancelled = booted.handle(
            "agent.model.cancel",
            {"name": NAME, "operationId": pending.operation_id, "expectedBindingRevision": 0},
            _trusted_message_origin="ipc",
        )
        assert cancelled["ok"] is True
        assert cancelled["binding"] is None
        assert cancelled["operation"]["phase"] == "cancelled"
        assert cancelled["operation"]["coordinationPhase"] == "compensated"
        after_cancel = runtime.lookup(cell.cell_id)
        assert _repaired(after_cancel, after_fail)
        member_after_cancel = (after_cancel.param("cell.members") or {}).get(after_fail.uri, {})
        assert "kind" not in member_after_cancel and "model" not in member_after_cancel
        assert booted.desired_state.load().model_bindings == ()
        assert launcher.launches == [] and _durable_rows(booted) == []

        monkeypatch.setattr(store, "finalize", real_finalize)
        assert booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace, "model": MODEL})["ok"] is True
        assert len(launcher.launches) == 1
        assert _repaired(runtime.lookup(cell.cell_id), booted.agents.get(NAME))
        _manager_healthy(booted)
    finally:
        close()


def test_detached_first_start_uses_single_configure_authorization_when_next_catalog_empties(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    workspace = app.test_workspace
    before, _old = _as_left_by_the_earlier_version(app, False)

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        runtime, _agent, cell = _cell(booted, NAME)
        catalogs = iter([(MODEL,), ()])
        seen: list[tuple[str, ...]] = []

        def list_models() -> tuple[str, ...]:
            result = next(catalogs)
            seen.append(result)
            return result

        booted.model_provider = SimpleNamespace(list_models=list_models)
        with pytest.raises(DaemonRequestError) as refused:
            booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace, "model": MODEL})
        assert refused.value.code == ipc_errors.TARGET_NOT_FOUND
        assert (refused.value.data or {}).get("phase") == "admission"
        assert (refused.value.data or {}).get("problem") == "no-models"
        assert seen == [(MODEL,), ()]

        after_fail = booted.agents.get(NAME)
        assert (after_fail.uri, after_fail.agent_id, after_fail.entity_token) == (
            before.uri, before.agent_id, before.entity_token
        )
        assert dict(after_fail.capabilities)["custody"] == "daemon"
        assert "attached" not in after_fail.capabilities
        repaired = runtime.lookup(cell.cell_id)
        assert _repaired(repaired, after_fail)
        member_intent = (repaired.param("cell.members") or {}).get(after_fail.uri, {})
        assert member_intent.get("kind") == "claude" and member_intent.get("model") == MODEL
        store_state = booted.desired_state.model_binding_store.status(after_fail.agent_id, after_fail.uri)
        assert store_state.pending is None and store_state.binding is not None
        assert store_state.binding.binding_revision == 1
        assert store_state.binding.configuration.harness == "claude"
        assert store_state.binding.configuration.model == MODEL
        assert len(booted.desired_state.load().model_bindings) == 1
        assert launcher.launches == [] and _durable_rows(booted) == []

        booted.model_provider = SimpleNamespace(list_models=lambda: (MODEL,))
        _start(booted, workspace)
        assert len(launcher.launches) == 1
        assert _repaired(runtime.lookup(cell.cell_id), booted.agents.get(NAME))
        _manager_healthy(booted)
    finally:
        close()


def test_detached_first_start_refuses_invalid_repaired_cell_structure_without_mutation(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    workspace = app.test_workspace
    before, old = _as_left_by_the_earlier_version(app, False)
    runtime_before, _, _ = _cell(app, NAME)
    params = {key: old.param(key) for key in old.params}
    invalid = runtime_before.update(
        old.cell_id,
        params={**params, "cell.members": {"ghost": {}}},
        expect_revision=old.revision,
    )

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        runtime, _agent, cell = _cell(booted, NAME)
        assert cell == invalid
        with pytest.raises(DaemonRequestError) as refused:
            booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace, "model": MODEL})
        assert refused.value.code == ipc_errors.MODEL_CONFIGURATION_CONFLICT
        assert (refused.value.data or {}).get("reason") == "cell-intent-mismatch"
        after = booted.agents.get(NAME)
        assert (after.uri, after.agent_id, after.entity_token) == (
            before.uri, before.agent_id, before.entity_token
        )
        assert dict(after.capabilities) == {"custody": "external", "attached": False}
        assert runtime.lookup(cell.cell_id) == invalid
        assert booted.desired_state.load().model_bindings == ()
        assert booted.desired_state.model_binding_store.status(before.agent_id, before.uri).pending is None
        assert launcher.launches == [] and _durable_rows(booted) == []
    finally:
        close()


def test_detached_first_start_refuses_cell_revision_drift_during_authorize_without_mutation(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    workspace = app.test_workspace
    before, old = _as_left_by_the_earlier_version(app, False)

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        runtime, _agent, cell = _cell(booted, NAME)
        drifted: list[Any] = []

        def drift_then_list() -> tuple[str, ...]:
            current = runtime.lookup(cell.cell_id)
            params = {key: current.param(key) for key in current.params}
            updated = runtime.update(
                current.cell_id,
                params={**params, "cell.members": {"ghost": {}}},
                expect_revision=current.revision,
            )
            drifted.append(updated)
            return (MODEL,)

        booted.model_provider = SimpleNamespace(list_models=drift_then_list)
        with pytest.raises(DaemonRequestError) as refused:
            booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace, "model": MODEL})
        assert refused.value.code == ipc_errors.MODEL_CONFIGURATION_CONFLICT
        assert (refused.value.data or {}).get("reason") == "cell-revision-mismatch"
        assert len(drifted) == 1 and drifted[0].revision == old.revision + 1
        after = booted.agents.get(NAME)
        assert (after.uri, after.agent_id, after.entity_token) == (
            before.uri, before.agent_id, before.entity_token
        )
        assert dict(after.capabilities) == {"custody": "external", "attached": False}
        assert runtime.lookup(cell.cell_id) == drifted[0]
        assert booted.desired_state.load().model_bindings == ()
        assert booted.desired_state.model_binding_store.status(before.agent_id, before.uri).pending is None
        assert launcher.launches == [] and _durable_rows(booted) == []
    finally:
        close()


def test_detached_first_start_accepts_preexisting_own_member_param_after_repair(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    workspace = app.test_workspace
    before, old = _as_left_by_the_earlier_version(app, False)
    runtime_before, _, _ = _cell(app, NAME)
    params = {key: old.param(key) for key in old.params}
    runtime_before.update(
        old.cell_id,
        params={**params, "cell.members": {before.uri: {}}},
        expect_revision=old.revision,
    )

    booted, launcher, close = _boot(_shut_down(app), monkeypatch)
    try:
        runtime, _agent, cell = _cell(booted, NAME)
        assert booted.handle("agent.start", {"name": NAME, "harness": "claude", "cwd": workspace, "model": MODEL})["ok"] is True
        assert len(launcher.launches) == 1
        after = booted.agents.get(NAME)
        assert dict(after.capabilities)["custody"] == "daemon"
        assert "attached" not in after.capabilities
        wait_until(lambda: _repaired(runtime.lookup(cell.cell_id), after), timeout=30.0)
        _manager_healthy(booted)
    finally:
        close()
