"""Use the installed CLI and scheduled launch entry points with real model persistence."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app as cli
from mobe.cli.commands.common.services import get_services
from mobe.core.app.application.model_binding.configure import choice
from mobe.core.app.application.model_binding.configure import service as model_configuration
from mobe.core.app.composition.cells.member_rows.rows import CellReconcileStartBarrier
from mobe.core.runtime.agent.desired_state.bindings.models import MODEL_BINDING_OPERATION_LIMIT
from mobe.core.runtime.agent.desired_state.bindings.schema import insert_operation
from mobe.core.runtime.agent.model_binding.logical import logical_configuration
from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import rig as rig
from tests.identity.agents.registry.entity.support import _scheduled_routine, enable_routine_coordinator

from .test_managed_start import (
    HARNESSES,
    MODEL,
    add_harness_member,
    managed as managed,
    request,
    select_model,
    start_scheduled,
)

REFUSAL = {
    "workflow": "请在工作流的 launch.model 中填写 Magpie 模型。",
    "routine": "请在例程的 launch.model 中填写 Magpie 模型。",
}
MISSING_MODEL_ERROR = {
    "ok": False,
    "code": "TARGET_NOT_FOUND",
    "error": "TARGET_NOT_FOUND: validate/model-not-found",
    "data": {"phase": "validate", "reason": "model-not-found"},
}


@pytest.fixture
def invoke(managed, monkeypatch):
    daemon, _ = managed
    services = get_services()
    monkeypatch.setattr(services, "require_initialized_mobe_home", lambda: None)

    def ipc(method, params=None, **_options):
        try:
            return request(daemon, method, params or {})
        except DaemonRequestError as error:
            raise services.CliError(error.code, str(error), error.data) from error

    monkeypatch.setattr(support, "_daemon_request", ipc)
    return lambda name, *options: CliRunner().invoke(cli, ["agent", "start", "--name", name, "--json", *options])


def binding(app, name):
    return request(app, "agent.model.status", {"name": name})["binding"]


def model_error(code, phase, reason, *, guidance=None, problem=None):
    message = f"{code}: {phase}/{reason}"
    if guidance is not None:
        message = f"{message}. {guidance}"
    data = {"phase": phase, "reason": reason}
    if problem is not None:
        data["problem"] = problem
    return code, message, data


def error_details(error):
    return error.code, str(error), error.data


def check_running(app, name, harness, launcher):
    state = request(app, "agent.model.status", {"name": name})
    assert state["cell"]["intentMatches"] is True
    saved = state["binding"]
    assert (saved["configuration"]["harness"], saved["configuration"]["model"]) == (harness, MODEL)
    [(launch, _, program)] = launcher.launches
    assert program.running and (launch.name, launch.harness, launch.model) == (name, harness, MODEL)
    assert launch.model_binding == {key: saved[key] for key in ("bindingRef", "bindingRevision")}


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("existing", [False, True], ids=["new-name", "existing-unbound"])
def test_cli_explicit_model_is_saved_and_used_to_start(managed, invoke, harness, existing):
    app, launcher = managed
    if existing:
        assert request(app, "agent.create", {"name": "writer"})["ok"]
    args = ("--", "--approve") if harness == "pi" else ()
    result = invoke("writer", harness, "--cwd", app.test_workspace, "--model", MODEL, *args)
    assert result.exit_code == 0 and json.loads(result.stdout)["ok"], result.output
    check_running(app, "writer", harness, launcher)


@pytest.mark.parametrize("harness", HARNESSES)
def test_cli_refuses_launch_if_save_fails(managed, invoke, harness):
    app, launcher = managed
    assert request(app, "agent.create", {"name": "writer"})["ok"]
    prior = app.agents.require("writer")
    args = ("--", "--approve") if harness == "pi" else ()
    result = invoke("writer", harness, "--cwd", app.test_workspace, "--model", "group/missing", *args)
    assert result.exit_code == 1 and json.loads(result.stdout) == MISSING_MODEL_ERROR, result.output
    assert app.agents.require("writer").entity_token == prior.entity_token
    assert not launcher.launches and binding(app, "writer") is None


@pytest.fixture(params=["missing", "offline"], ids=["model-not-found", "gateway-unavailable"])
def model_catalog_failure(managed, monkeypatch, request):
    app, _ = managed
    if request.param == "missing":
        return "group/missing", model_error("TARGET_NOT_FOUND", "validate", "model-not-found")

    guidance = "Open the model gateway and try again."

    def unavailable():
        raise ModelProviderError("gateway_offline", guidance=guidance)

    monkeypatch.setattr(app.model_provider, "list_models", unavailable)
    return MODEL, model_error(
        "SERVICE_UNAVAILABLE", "validate", "gateway-unavailable", guidance=guidance, problem="unknown"
    )


def test_start_preserves_catalog_selection_refusal(managed, model_catalog_failure):
    app, launcher = managed
    target = {"name": "writer"}
    assert request(app, "agent.create", target)["ok"]
    model, expected = model_catalog_failure
    cell_revision = request(app, "agent.model.status", target)["cell"]["revision"]
    with pytest.raises(DaemonRequestError) as configure:
        request(app, "agent.model.configure", {
            **target, "operationId": "select-model", "expectedCellRevision": cell_revision,
            "expectedBindingRevision": 0, "configuration": {"harness": "claude", "model": model},
        })
    assert error_details(configure.value) == expected

    with pytest.raises(DaemonRequestError) as start:
        request(app, "agent.start", {**target, "harness": "claude", "model": model})
    assert error_details(start.value) == error_details(configure.value)
    assert binding(app, "writer") is None and not launcher.launches


@pytest.mark.parametrize("source", ["workflow", "routine", "durable-routine"])
def test_scheduled_start_preserves_catalog_selection_refusal(managed, model_catalog_failure, source):
    app, launcher = managed
    name = "writer"
    assert request(app, "agent.create", {"name": name})["ok"]
    model, expected = model_catalog_failure
    if source == "workflow":
        with pytest.raises(DaemonRequestError) as refused:
            start_scheduled(app, source, name, "claude", model)
    else:
        app._restore_done.set()
        if source == "durable-routine":
            enable_routine_coordinator(app, app.state_dir)
            coordinator = app._routine_coordinator.coordinator
            coordinator.ensure_coordinator = app._ensure_added_routine_coordinator
            coordinator.retire_coordinator = app._retire_routine_coordinator
        document = _scheduled_routine("daily", app.agents.require(name).uri).replace("actor:", "produces:", 1)
        document += f"launch: {{harness: claude, model: {model}}}\n"
        with pytest.raises(DaemonRequestError) as refused:
            request(app, "routine.add", {"yaml": document, "actor": f"user:{app.owner}"})
        assert request(app, "routine.list", {"actor": f"user:{app.owner}"})["routines"] == []
    assert error_details(refused.value) == expected
    assert binding(app, name) is None and not launcher.launches


@pytest.mark.parametrize("reason", ["invalid-selection", "operation-limit-setting"])
def test_start_preserves_invalid_model_configuration(managed, reason):
    app, launcher = managed
    assert request(app, "agent.create", {"name": "writer"})["ok"]
    model = "group/invalid\tmodel" if reason == "invalid-selection" else MODEL
    if reason == "operation-limit-setting":
        (app.mobe_home / "settings.json").write_text('{"modelBinding": {"operationLimit": 0}}', encoding="utf-8")

    with pytest.raises(DaemonRequestError) as refused:
        request(app, "agent.start", {"name": "writer", "harness": "claude", "model": model})

    assert error_details(refused.value) == model_error("MODEL_CONFIGURATION_INVALID", "validate", reason)
    assert binding(app, "writer") is None and not launcher.launches


def test_start_preserves_model_cell_revision_conflict(managed, monkeypatch):
    app, launcher = managed
    target = {"name": "writer"}
    assert request(app, "agent.create", target)["ok"]
    handle = model_configuration.handle

    def status_before_cell_edit(application, method, params):
        result = handle(application, method, params)
        if method == "status":
            add_harness_member(app, target, "reviewer", "claude")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(model_configuration, "handle", status_before_cell_edit)
        with pytest.raises(DaemonRequestError) as refused:
            request(app, "agent.start", {**target, "harness": "claude", "model": MODEL})

    assert error_details(refused.value) == model_error(
        "MODEL_CONFIGURATION_CONFLICT", "bind", "cell-revision-mismatch",
    )
    assert binding(app, "writer") is None and not launcher.launches


def test_start_preserves_unreachable_model_cell_source(managed, monkeypatch):
    app, launcher = managed
    target = {"name": "writer"}
    assert request(app, "agent.create", target)["ok"]

    def unavailable():
        raise OSError("source unavailable")

    monkeypatch.setattr(app, "_require_orgfs_runtime", unavailable)
    with pytest.raises(DaemonRequestError) as refused:
        request(app, "agent.start", {**target, "harness": "claude", "model": MODEL})

    assert error_details(refused.value) == (
        "ORG_SOURCE_UNREACHABLE",
        "OrgFS is unavailable (source unavailable); cell editing failed closed",
        None,
    )
    assert binding(app, "writer") is None and not launcher.launches


def test_start_preserves_model_target_removed_during_selection(managed, monkeypatch):
    app, launcher = managed
    target = {"name": "writer"}
    assert request(app, "agent.create", target)["ok"]
    agent = app.agents.require("writer")
    handle = model_configuration.handle

    def status_before_removal(application, method, params):
        result = handle(application, method, params)
        if method == "status":
            assert app.agents.destroy(agent.actor, expected_entity_token=agent.entity_token)
        return result

    monkeypatch.setattr(model_configuration, "handle", status_before_removal)
    with pytest.raises(DaemonRequestError) as refused:
        request(app, "agent.start", {**target, "harness": "claude", "model": MODEL})

    assert error_details(refused.value) == (
        "AGENT_NOT_FOUND", f"no agent named {agent.actor!r} on this machine", None,
    )
    assert app.agents.get("writer") is None and not launcher.launches


def test_start_preserves_model_cell_intent_conflict(managed):
    app, launcher = managed
    assert request(app, "agent.create", {"name": "writer"})["ok"]
    target = {"name": "writer", "member": "undeclared"}

    with pytest.raises(DaemonRequestError) as refused:
        request(app, "agent.start", {**target, "harness": "claude", "model": MODEL})

    assert error_details(refused.value) == model_error(
        "MODEL_CONFIGURATION_CONFLICT", "bind", "cell-intent-mismatch",
    )
    assert request(app, "agent.model.status", target)["binding"] is None
    assert not launcher.launches


def test_start_preserves_unknown_model_cell_write_outcome(managed, monkeypatch):
    app, launcher = managed
    target = {"name": "writer"}
    assert request(app, "agent.create", target)["ok"]

    def lost_write_reply(*args, **kwargs):
        raise OSError("Isolated Cell writer unavailable")

    monkeypatch.setattr(app._cell_runtime, "update", lost_write_reply)
    with pytest.raises(DaemonRequestError) as refused:
        request(app, "agent.start", {**target, "harness": "claude", "model": MODEL})

    assert error_details(refused.value) == model_error(
        "MODEL_CONFIGURATION_INCOMPLETE", "bind", "cell-outcome-unknown",
    )
    assert binding(app, "writer") is None and not launcher.launches


@pytest.mark.parametrize("capacity", [False, True], ids=["pending-operation", "operation-capacity"])
def test_start_preserves_model_operation_refusal(managed, capacity):
    app, launcher = managed
    target = {"name": "writer"}
    assert request(app, "agent.create", target)["ok"]
    agent = app.agents.require("writer")
    store = app.desired_state.model_binding_store
    selection = logical_configuration(agent.uri, {"harness": "claude", "model": MODEL})
    prepared = store.prepare(agent.agent_id, agent.uri, "pending", 0, selection.to_json())
    if capacity:
        cancelled = store.cancel(agent.agent_id, agent.uri, "pending", prepared.request_digest, 0)
        with app.desired_state.state_db.transaction() as db:
            for index in range(1, MODEL_BINDING_OPERATION_LIMIT):
                insert_operation(db, replace(cancelled, operation_id=f"cancelled-{index}"))
        expected = model_error("MODEL_OPERATION_CAPACITY_EXCEEDED", "bind", "operation-capacity")
    else:
        expected = model_error("MODEL_CONFIGURATION_INCOMPLETE", "bind", "operation-in-progress")

    with pytest.raises(DaemonRequestError) as refused:
        request(app, "agent.start", {**target, "harness": "claude", "model": MODEL})

    assert error_details(refused.value) == expected
    assert binding(app, "writer") is None and not launcher.launches


def test_start_preserves_old_program_refusal(managed, monkeypatch):
    app, launcher = managed
    target = {"name": "writer"}
    assert request(app, "agent.create", target)["ok"]
    agent = app.agents.require("writer")
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        "claude", agent.actor, cwd=app.test_workspace, status="running",
    ))
    before = app.desired_state.load().harnesses
    monkeypatch.setattr(choice, "_program_ended", lambda app, key: False)

    cell_revision = request(app, "agent.model.status", target)["cell"]["revision"]
    with pytest.raises(DaemonRequestError) as configure:
        request(app, "agent.model.configure", {
            **target, "operationId": "select-model", "expectedCellRevision": cell_revision,
            "expectedBindingRevision": 0, "configuration": {"harness": "claude", "model": MODEL},
        })
    assert error_details(configure.value) == (
        "MODEL_CONFIGURATION_INCOMPLETE",
        "模型没有保存：还不能确定这个 Agent 的旧程序已经结束。旧的设置没有变，请稍后再试。",
        {"phase": "bind", "reason": "old-program-running"},
    )

    with pytest.raises(DaemonRequestError) as start:
        request(app, "agent.start", {**target, "harness": "claude", "model": MODEL})

    assert error_details(start.value) == error_details(configure.value)
    assert app.desired_state.load().harnesses == before
    assert binding(app, "writer") is None and not launcher.launches


def test_start_preserves_runtime_option_refusal_for_a_saved_model(managed):
    app, launcher = managed
    target = {"name": "writer"}
    assert request(app, "agent.create", target)["ok"]
    saved = select_model(app, target, "claude")

    with pytest.raises(DaemonRequestError) as refused:
        request(app, "agent.start", {**target, "harness": "codex"})

    assert error_details(refused.value) == model_error("MODEL_COMBINATION_UNSUPPORTED", "admission", "runtime-option")
    assert binding(app, "writer") == saved and not launcher.launches


def test_cli_keeps_a_new_agent_after_a_failed_save_and_can_retry(managed, invoke):
    app, launcher = managed
    start = ("claude", "--cwd", app.test_workspace, "--model")
    assert app.agents.get("writer") is None

    failed = invoke("writer", *start, "group/missing")

    body = json.loads(failed.stdout)
    assert failed.exit_code == 1 and body["ok"] is False, failed.output
    assert (body["code"], body["data"]) == (MISSING_MODEL_ERROR["code"], MISSING_MODEL_ERROR["data"])
    kept = app.agents.get("writer")
    assert kept is not None
    assert body["error"].startswith(MISSING_MODEL_ERROR["error"])
    assert body["error"].endswith(
        f"Agent {kept.uri} was created and kept, but this program was not started. "
        "Start it again with a model that works, or delete it."
    )
    assert binding(app, "writer") is None
    assert not launcher.launches and not app.desired_state.load().harnesses

    retried = invoke("writer", *start, MODEL)

    assert retried.exit_code == 0 and json.loads(retried.stdout)["ok"], retried.output
    assert app.agents.require("writer").entity_token == kept.entity_token
    check_running(app, "writer", "claude", launcher)


def test_cli_explains_native_provider_conflict_with_saved_magpie_model(managed, invoke):
    app, launcher = managed
    assert request(app, "agent.create", {"name": "writer"})["ok"]
    agent = app.agents.require("writer")
    prior = select_model(app, {"name": "writer"}, "claude", MODEL)
    requested = "native-test-model"

    result = invoke("writer", "claude", "--cwd", app.test_workspace, "--provider", "deepseek", "--model", requested)

    body = json.loads(result.stdout)
    assert result.exit_code == 1 and body["ok"] is False, result.output
    assert body["code"] == "MODEL_COMBINATION_UNSUPPORTED"
    detail = body["error"]
    assert agent.uri in detail and f"already has {MODEL}" in detail
    assert requested in detail and "deepseek" in detail
    assert "Nothing was started" in detail
    assert "mobe agent model configure" in detail and "another name" in detail
    assert binding(app, "writer") == prior
    assert not launcher.launches and not app.desired_state.load().harnesses


@pytest.mark.parametrize("harness", HARNESSES)
def test_cli_does_not_replace_another_saved_model(managed, invoke, harness):
    app, launcher = managed
    assert request(app, "agent.create", {"name": "writer"})["ok"]
    prior = select_model(app, {"name": "writer"}, harness, "group/other")
    args = ("--", "--approve") if harness == "pi" else ()
    result = invoke("writer", harness, "--cwd", app.test_workspace, "--model", MODEL, *args)
    body = json.loads(result.stdout)
    assert result.exit_code == 1 and body["ok"] is False, result.output
    assert "model configure" in body["error"], result.output
    assert not launcher.launches and binding(app, "writer") == prior


@pytest.mark.parametrize("harness", HARNESSES)
def test_cli_plain_start_uses_only_a_saved_model(managed, invoke, harness):
    app, launcher = managed
    assert request(app, "agent.create", {"name": "writer", "preferredHarness": harness})["ok"]
    args = ("--", "--approve") if harness == "pi" else ()
    result = invoke("writer", harness, "--cwd", app.test_workspace, *args)
    assert (result.exit_code, json.loads(result.stdout)["code"]) == (1, "MODEL_CONFIGURATION_INCOMPLETE"), result.output
    assert not launcher.launches

    select_model(app, {"name": "writer"}, harness)
    result = invoke("writer", harness, "--cwd", app.test_workspace, *args)
    assert result.exit_code == 0 and json.loads(result.stdout)["ok"], result.output
    check_running(app, "writer", harness, launcher)


def test_cli_tier_without_an_explicit_model_refuses_to_start(managed, invoke):
    app, launcher = managed
    result = invoke("writer", "--tier", "fast")
    body = json.loads(result.stdout)
    assert result.exit_code == 1 and body["ok"] is False, result.output
    assert "请用 --model 指定要保存的 Magpie 模型。" in body["error"]
    assert not launcher.launches and app.agents.get("writer") is None


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("source", REFUSAL)
@pytest.mark.parametrize("existing", [False, True], ids=["new-name", "existing-unbound"])
@pytest.mark.parametrize("model", [None, MODEL], ids=["missing-launch-model", "explicit-launch-model"])
def test_scheduled_launch_saves_its_declared_model(managed, source, harness, existing, model):
    app, launcher = managed
    if existing:
        assert request(app, "agent.create", {"name": "writer"})["ok"]
    if model is None:
        with pytest.raises(DaemonRequestError) as refused:
            start_scheduled(app, source, "writer", harness, None)
        assert REFUSAL[source] in str(refused.value)
        assert not launcher.launches
    else:
        start_scheduled(app, source, "writer", harness, model)
        check_running(app, "writer", harness, launcher)


@pytest.fixture(params=[False, True], ids=["without-launch", "without-model"])
def routine_without_model(managed, request):
    app, _ = managed
    routine: dict[str, object] = {"name": "daily", "produces": app._agent_address("writer")}
    if request.param:
        routine["launch"] = {"harness": "claude", "cwd": app.test_workspace}
    return routine


def test_routine_without_a_launch_does_not_choose_a_default_model(managed, routine_without_model):
    app, launcher = managed
    app._restore_done.set()
    with pytest.raises(DaemonRequestError) as refused:
        app._ensure_routine_coordinator(routine_without_model, recovering=False)

    error = refused.value
    assert (error.code, str(error), error.data) == (
        "MODEL_CONFIGURATION_INCOMPLETE", REFUSAL["routine"],
        {"phase": "bind", "reason": "model-not-chosen"},
    )
    assert getattr(error, "permanent_start_failure", False) is True
    assert getattr(error, "start_precondition_failure", False) is True
    assert not launcher.launches and app.agents.get("writer") is None


def test_routine_restore_reports_a_missing_model_once(managed, routine_without_model, monkeypatch):
    app, launcher = managed
    faults = []
    service = SimpleNamespace(
        list=lambda: {"routines": [routine_without_model]},
        report_fault=lambda **fault: faults.append(fault) or True,
    )
    with monkeypatch.context() as patch:
        patch.setattr(app, "_routine_service", service)
        barrier = CellReconcileStartBarrier(opened=False)
        barrier.when_open(app._reconcile_routine_coordinators)
        assert faults == []

        app._restore_done.set()
        assert barrier.open() == ()
        barrier.close()
        assert barrier.open() == ()

    assert faults == [{
        "name": "daily", "code": "MODEL_CONFIGURATION_INCOMPLETE", "detail": REFUSAL["routine"],
    }]
    assert not launcher.launches and not app.desired_state.load().harnesses
    assert app.agents.get("writer") is None
