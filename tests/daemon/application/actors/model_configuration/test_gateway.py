"""S1 uses an isolated Cell and durable store with a deterministic provider port."""

import pytest

from mobe.core.app.application.model_binding.configure.service import gateway_binding
from mobe.core.edge.adapters.harness.pi.interface import OLD_PI_VERSION_TEXT, PI_VERSION_TEXT
from mobe.core.runtime.agent.interface import logical_configuration
from mobe.core.runtime.ports import ModelExecution, ModelProviderError
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import rig as rig
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from .test_coordinator import setup as setup


class Provider:
    def __init__(self):
        self.models = ("group/work", "group/other")
        self.lookups = 0
        self.problem = "not-running"
        self.guidance = None
        self.on_prepare = None

    def list_models(self):
        self.lookups += 1
        if self.models is None:
            error = ModelProviderError("gateway_offline", guidance=self.guidance)
            error.problem = self.problem
            raise error
        return self.models

    def prepare_model(self, model_id):
        models = self.list_models()
        if model_id not in models:
            raise ModelProviderError("model_not_found" if models else "no_models")
        if self.on_prepare:
            self.on_prepare()
        return ModelExecution(model_id, "http://127.0.0.1:9876")


@pytest.fixture(autouse=True)
def terminal_agents(monkeypatch):
    """These cases start or save terminal Agents, which Windows refuses first (#2772)."""

    monkeypatch.setattr("mobe.core.app.application.model_binding.admission.terminal_agents_supported", lambda: True)


@pytest.fixture
def gateway(setup):
    from mobe.core.app.application import DaemonApplication

    app, agent, _, _, _ = setup
    app.model_catalog_report = lambda: DaemonApplication.model_catalog_report(app)
    app.owner = agent.owner = "alice"
    agent.uri = "member"
    app.model_provider = Provider()
    runtime, models = gateway_binding(
        app, {"name": agent.actor}, supports=lambda h, m: (h, m) == ("pi", "headless")
    )
    selection = logical_configuration(
        "member", {"model": "group/work", "mode": "headless", "harness": "pi"}
    )
    return runtime, models, app.model_provider, selection


@pytest.mark.parametrize(("change", "code"), [
    ({"connectionRef": "old"}, "MODEL_CONFIGURATION_INVALID"),
    ({"model": "group/work\n"}, "MODEL_CONFIGURATION_INVALID"),
    ({"mode": "interactive"}, "MODEL_COMBINATION_UNSUPPORTED"),
])
def test_invalid_or_unsupported_selection_precedes_directory_io(gateway, change, code):
    runtime, _, provider, _ = gateway
    selection = {"harness": "pi", "model": "group/work", "mode": "headless"} | change
    with pytest.raises(DaemonRequestError) as exc:
        runtime.configure_selection("create", 0, 1, selection)
    assert exc.value.code == code
    assert provider.lookups == 0
    assert not runtime.status().operations


@pytest.mark.parametrize("mode", ["headless", "interactive"])
def test_agy_refuses_logical_selection_before_catalog_or_cell_write(setup, gateway, mode):
    app, agent, *_ = setup
    runtime, _ = gateway_binding(app, {"name": agent.actor}, supports=lambda *_: True)
    before = runtime.cell.read()
    selection = {"harness": "agy", "mode": mode, "model": "group/work"}
    with pytest.raises(DaemonRequestError) as exc:
        runtime.configure_selection("create", 0, before[0].revision, selection)
    assert exc.value.code == "MODEL_COMBINATION_UNSUPPORTED"
    assert exc.value.data == {"phase": "admission", "reason": "runtime-option"}
    assert app.model_provider.lookups == 0
    assert not runtime.status().operations
    assert runtime.cell.read() == before


def test_saved_agy_logical_binding_refused_before_worker_start_or_restore(setup, gateway):
    from dataclasses import replace
    from mobe.core.app.application.model_binding.admission import pin, select
    from mobe.kernel import HarnessLaunchSpec

    app, agent, *_ = setup
    runtime, *_ = gateway
    spec = HarnessLaunchSpec("agy", agent.actor, True)
    assert pin(app, spec) is spec
    runtime.authorize = lambda _: None
    receipt = runtime.configure_selection("saved", 0, 1, {"harness": "agy", "mode": "headless", "model": "group/work"})
    saved = replace(spec, model="group/work", session_ref="previous", model_binding={
        "bindingRef": receipt.binding_ref, "bindingRevision": receipt.result_revision,
    })
    for check, launch in ((pin, spec), (select, saved)):
        with pytest.raises(DaemonRequestError) as exc:
            check(app, launch)
        assert exc.value.code == "MODEL_COMBINATION_UNSUPPORTED"
        assert exc.value.data == {"phase": "admission", "reason": "runtime-option"}
    assert app.model_provider.lookups == 0


def test_daemon_pins_logical_model_before_worker_composition(setup, gateway):
    from mobe.core.app.application.model_binding.admission import pin
    from mobe.kernel import HarnessLaunchSpec

    app, agent, *_ = setup
    runtime, _, _, selection = gateway
    receipt = runtime.configure("create", 0, 1, selection)
    pinned = pin(app, HarnessLaunchSpec("pi", agent.actor, True))
    assert pinned.model == selection.model
    assert pinned.model_provider is None
    assert pinned.model_binding == {
        "bindingRef": receipt.binding_ref,
        "bindingRevision": receipt.result_revision,
    }


@pytest.mark.parametrize("source", ["gateway", "connection"])
def test_start_failure_uses_current_member_model_without_profile_or_gateway_reads(setup, gateway, monkeypatch, source):
    from dataclasses import replace

    from mobe.core.app.application.messaging.status.snapshots import _WorkerSnapshotMixin, _WorkerStatusSnapshot
    from mobe.core.app.application.model_binding.admission import pin
    from mobe.core.app.lifecycle_manager import LifecycleOperation
    from mobe.core.runtime.agent.interface import intent_digest
    from tests.daemon.lifecycle.process.manager.support import _spec

    app, agent, connection, build, _ = setup
    runtime, _, provider, selection = gateway
    if source == "connection":
        runtime = build()
        selection = replace(connection, intent_digest=intent_digest("member", connection.harness, connection.model))
    runtime.configure("create", 0, 1, selection)
    agent.entity_token = "incarnation"
    agent.preferred_harness = agent.last_harness = selection.harness
    agent.cwd = agent.model = agent.provider = None
    target = replace(_spec(agent.actor), actor=agent.uri)
    spec = pin(app, replace(target.harness, harness=selection.harness))
    desired = app.desired_state.load()
    calls = provider.lookups

    def read(launch=spec, state=desired, error="private worker output"):
        operation = replace(LifecycleOperation.create("failed", replace(target, harness=launch)),
                            observed_entity_token="incarnation")
        view = _WorkerStatusSnapshot(
            statuses=(), running_by_actor={}, session_ref_by_actor={}, desired=state,
            start_failures={agent.uri: (operation, error, 42)},
        )
        app._current_worker_snapshot = lambda: view
        return _WorkerSnapshotMixin._startup_failure_field(app, agent)

    with monkeypatch.context() as patch:
        patch.setattr(app.desired_state, "load", lambda: pytest.fail("use the directory's existing snapshot"))
        failure = read()["startupFailure"]
        assert failure["operationId"] == "failed" and failure["code"] == "HARNESS_START_FAILED"
        assert "private worker output" not in str(failure)
        for saved in (PI_VERSION_TEXT, OLD_PI_VERSION_TEXT):
            refused = read(error=f"private worker output {saved}")["startupFailure"]
            assert refused == {**failure, "message": PI_VERSION_TEXT}
        assert spec.model not in str(failure)
        assert (spec.model_provider is not None) == (source == "connection")
        assert provider.lookups == calls
        assert read(replace(spec, model=None, model_binding=None)) == {}
        assert read(replace(spec, member="another-member")) == {}
        assert read(replace(spec, model_binding={**spec.model_binding, "bindingRef": "replaced"})) == {}
        assert read(replace(spec, model_binding={**spec.model_binding, "bindingRevision": 2})) == {}
        assert read(replace(spec, model="group/other")) == {}
        assert read(replace(spec, model_provider="another-provider")) == {}
        assert read(replace(spec, headless=False)) == {}
        patch.setattr(app._cell_runtime, "lookup", lambda _: None)
        assert read() == {}

    store = app.desired_state.model_binding_store
    store.mark_cleanup(agent.agent_id, agent.entity_token, "destroy")
    assert read(state=app.desired_state.load()) == {}
    store.rollback_cleanup(agent.agent_id, agent.entity_token, "destroy")
    assert read(state=app.desired_state.load()) == {"startupFailure": failure}

    pending = store.prepare(agent.agent_id, agent.uri, "again", 1, selection.to_json())
    assert read(state=app.desired_state.load()) == {}
    store.finalize(agent.agent_id, agent.uri, "again", pending.request_digest, 1)
    assert read(state=app.desired_state.load()) == {}
    agent.model = spec.model
    assert read(state=None) == {}
    assert read(state=app.desired_state.load()) == {}


def test_worker_composition_prepares_exact_logical_model(setup, gateway, tmp_path):
    from types import SimpleNamespace

    from mobe.core.app.application.model_binding.admission import pin
    from mobe.core.app.application.netendpoints.endpoints import compose_daemon_worker_launch
    from mobe.kernel import HarnessLaunchSpec

    app, agent, *_ = setup
    runtime, _, _, selection = gateway
    runtime.configure("create", 0, 1, selection)
    spec = pin(app, HarnessLaunchSpec("pi", agent.actor, True))
    registry = SimpleNamespace(
        secret_inventory=lambda name: (),
        home_receipt=lambda name: SimpleNamespace(path=tmp_path / name),
        require=lambda name: SimpleNamespace(capabilities={}),
    )
    channel = SimpleNamespace(actor=agent.actor, identity_environment=dict)
    launch = compose_daemon_worker_launch(
        registry=registry, mobe_home=tmp_path, spec=spec, channel=channel,
        environ={"NO_PROXY": "first.test", "no_proxy": "second.test"}, app=app,
    )
    assert launch.model_execution == ModelExecution(selection.model, "http://127.0.0.1:9876")
    env = launch.environment.for_exec()
    for name in ("NO_PROXY", "no_proxy"):
        assert set(env[name].split(",")) == {"first.test", "second.test", "127.0.0.1", "localhost", "::1"}
    assert launch.native_auth_launch is None


def test_adopt_committed_selection_offline_then_use_normal_launch_gate(gateway):
    runtime, models, provider, selection = gateway
    provider.models = None
    snapshot = runtime.adopt_committed_selection(
        runtime.agent_id, runtime.member, selection.model, harness="pi",
        operation_id="land", expected_binding=0, expected_cell=1,
    )
    binding = runtime.active_status().binding
    assert snapshot == {"bindingRef": binding.binding_ref, "bindingRevision": 1}
    assert binding.configuration.model == selection.model
    assert provider.lookups == 0
    with pytest.raises(DaemonRequestError) as failed:
        models.prepare_launch(runtime, binding.binding_ref, 1, resume_model=selection.model)
    assert failed.value.code == "SERVICE_UNAVAILABLE"
    with pytest.raises(DaemonRequestError) as stale:
        runtime.adopt_committed_selection(
            runtime.agent_id, runtime.member, selection.model, harness="pi",
            operation_id="another", expected_binding=0, expected_cell=1,
        )
    assert stale.value.code == "MODEL_CONFIGURATION_CONFLICT"


def test_saved_logical_binding_alone_has_no_worker_launch_intent(setup, gateway, tmp_path):
    from mobe.core.app.application.model_binding.facts import launch_row

    app, agent, *_ = setup
    runtime, _, _, selection = gateway
    runtime.configure("create", 0, 1, selection)
    agent.cwd = str(tmp_path)
    assert launch_row(app, agent, agent.uri, None) is None


@pytest.mark.parametrize(("catalog", "reason"), [
    (("group/work",), "available"),
    (("group/other",), "model-not-found"),
    (None, "catalog-unavailable"),
])
def test_doctor_checks_saved_binding_before_first_launch(setup, gateway, catalog, reason, monkeypatch):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    app, agent, *_ = setup
    coordinator, _, provider, selection = gateway
    coordinator.configure("create", 0, 1, selection)
    from mobe.core.domain.cells.model import CellMember, thaw_json

    current, _ = coordinator.cell.read()
    params = thaw_json(current.params)
    params["cell.members"]["other"] = {"kind": "pi"}
    app._cell_runtime.update(current.cell_id, members=(*current.members, CellMember("other", "harness")),
                             params=params, expect_revision=current.revision)
    app.agents.list = lambda: (agent,)
    saved = app.desired_state.load()
    cell = coordinator.cell.read()
    assert saved.harnesses == ()
    assert len(saved.model_bindings) == 1
    provider.models = catalog
    lookups = provider.lookups
    def unexpected_write(*args, **kwargs):
        pytest.fail("diagnosis attempted to prepare a launch or write configuration")

    monkeypatch.setattr(provider, "prepare_model", unexpected_write)
    monkeypatch.setattr(app.desired_state.state_db, "transaction", unexpected_write)
    monkeypatch.setattr(app._cell_runtime, "update", unexpected_write)

    result = METHOD_REGISTRY.invoke(app, "doctor.model-catalog", {}, trusted_message_origin="ipc")

    assert result == {
        "catalog": "unavailable" if catalog is None else "available",
        "members": [
            {"agentId": agent.agent_id, "member": "member", "reason": reason},
            {"agentId": agent.agent_id, "member": "other", "reason": "unbound"},
        ],
        **({"problem": "not-running"} if catalog is None else {}),
    }
    assert provider.lookups == lookups + 1
    assert coordinator.cell.read() == cell
    assert app.desired_state.load() == saved


def test_doctor_excludes_user_cell_and_foreign_owner(setup, gateway):
    from types import SimpleNamespace
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    app, agent, *_ = setup
    coordinator, *_ = gateway
    current, _ = coordinator.cell.read()
    app._cell_runtime.update(current.cell_id, params={**current.params, "agent.template": "user"},
                             expect_revision=current.revision)
    app.agents.list = lambda: (SimpleNamespace(owner="other"), agent)
    assert METHOD_REGISTRY.invoke(app, "doctor.model-catalog", {}, trusted_message_origin="ipc") == {
        "catalog": "available", "members": [],
    }


def test_doctor_redacts_directory_timeout(setup, gateway, monkeypatch):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    app, agent, *_ = setup
    coordinator, _, directory, selection = gateway
    coordinator.configure("create", 0, 1, selection)
    app.agents.list = lambda: (agent,)

    def timed_out():
        raise TimeoutError("private endpoint detail")

    monkeypatch.setattr(directory, "list_models", timed_out)
    assert METHOD_REGISTRY.invoke(app, "doctor.model-catalog", {}, trusted_message_origin="ipc") == {
        "catalog": "unavailable",
        "members": [{"agentId": agent.agent_id, "member": "member", "reason": "catalog-unavailable"}],
        "problem": "unknown",
    }


def test_doctor_redacts_unavailable_member_inventory(setup, gateway, monkeypatch):
    import sqlite3
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    app, *_ = setup
    _, _, provider, _ = gateway

    def unreadable():
        raise sqlite3.OperationalError("private inventory detail")

    monkeypatch.setattr(app.desired_state, "load", unreadable)
    with pytest.raises(DaemonRequestError) as failure:
        METHOD_REGISTRY.invoke(app, "doctor.model-catalog", {}, trusted_message_origin="ipc")
    assert failure.value.code == "SERVICE_UNAVAILABLE"
    assert "private inventory detail" not in str(failure.value)
    assert failure.value.data is None
    assert provider.lookups == 0


def test_pinned_spec_survives_state_command_snapshot(setup, gateway):
    from mobe.core.app.application.model_binding.admission import pin
    from mobe.core.app.state_persistence.commands import _snapshot_payload
    from mobe.kernel import HarnessLaunchSpec

    app, agent, *_ = setup
    runtime, _, _, selection = gateway
    runtime.configure("create", 0, 1, selection)
    spec = pin(app, HarnessLaunchSpec("pi", agent.actor, True))
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection

    projection = HarnessLaunchProjection(spec.harness, spec.name, spec.headless, model_binding=spec.model_binding)
    command = EnsureHarnessCommand("first", projection, retained_stopped=spec)
    from mobe.core.runtime.agent.desired_state_io import _assert_immutable

    _assert_immutable(command)
    saved = _snapshot_payload(command)
    assert saved == command
    for snapshot in (saved.spec, saved.retained_stopped):
        with pytest.raises(TypeError):
            snapshot.model_binding["bindingRevision"] = 2


def test_directory_checked_before_prepare_and_final_receipt_replays_offline(gateway):
    runtime, models, provider, selection = gateway
    provider.models = ()
    with pytest.raises(DaemonRequestError) as exc:
        runtime.configure("create", 0, 1, selection)
    assert exc.value.code == "TARGET_NOT_FOUND"
    assert not runtime.status().operations
    provider.models = (selection.model,)
    result = runtime.configure_selection(
        "create",
        0,
        1,
        {
            "harness": "pi",
            "mode": "headless",
            "model": selection.model,
        },
    )
    provider.models = None
    lookups = provider.lookups
    assert runtime.configure("create", 0, 1, selection) == result
    assert provider.lookups == lookups
    with pytest.raises(DaemonRequestError) as exc:
        models.prepare_launch(runtime, result.binding_ref, 1)
    assert exc.value.code == "SERVICE_UNAVAILABLE"


def test_a_refused_start_or_selection_carries_the_gateway_guidance(gateway, monkeypatch):
    runtime, models, provider, selection = gateway
    result = runtime.configure("create", 0, 1, selection)

    def closed(*_args):
        raise ModelProviderError("service_manager_unavailable", guidance="Open it first.")

    monkeypatch.setattr(provider, "list_models", closed)
    for refused in (
        lambda: models.prepare_launch(runtime, result.binding_ref, 1),
        lambda: models.authorize(selection),
    ):
        with pytest.raises(DaemonRequestError, match="gateway-unavailable. Open it first.") as exc:
            refused()
        assert exc.value.code == "SERVICE_UNAVAILABLE"


def test_recovery_compares_exact_model_and_rechecks_revision_after_gateway_io(gateway):
    runtime, models, provider, selection = gateway
    first = runtime.configure("create", 0, 1, selection)
    provider.models = ("new-member", selection.model)
    execution = models.prepare_launch(
        runtime, first.binding_ref, 1, resume_model=selection.model
    )
    assert execution.model_id == selection.model
    with pytest.raises(DaemonRequestError) as exc:
        models.prepare_launch(runtime, first.binding_ref, 1, resume_model="new-member")
    assert exc.value.code == "MODEL_RESUME_MISMATCH"
    provider.models = ("new-member",)
    with pytest.raises(DaemonRequestError) as exc:
        models.prepare_launch(
            runtime, first.binding_ref, 1, resume_model=selection.model
        )
    assert exc.value.code == "TARGET_NOT_FOUND"
    provider.models = (selection.model,)
    provider.on_prepare = lambda: runtime.configure("again", 1, 2, selection)
    with pytest.raises(DaemonRequestError, match="revision-mismatch"):
        models.prepare_launch(runtime, first.binding_ref, 1)
    provider.on_prepare = None
    assert (
        models.prepare_launch(
            runtime, first.binding_ref, 2, resume_model=selection.model
        )
        == execution
    )


def test_cancel_prepared_selection_offline_and_cleanup_blocks_launch(
    gateway, monkeypatch
):
    runtime, models, provider, selection = gateway
    with monkeypatch.context() as patch:

        def interrupted(*args):
            raise OSError("interrupted before finalize")

        patch.setattr(runtime.store, "finalize", interrupted)
        with pytest.raises(DaemonRequestError, match="state-unreadable"):
            runtime.configure("create", 0, 1, selection)
    provider.models = None
    assert runtime.cancel("create", 0).phase == "cancelled"
    assert runtime.cell.read()[1] == {"kind": "claude"}
    provider.models = (selection.model,)
    op = runtime.configure("new", 0, runtime.cell.read()[0].revision, selection)
    runtime.store.mark_cleanup(runtime.agent_id, "entity", "attempt")
    with pytest.raises(DaemonRequestError, match="destroy-cleanup-pending"):
        models.prepare_launch(runtime, op.binding_ref, 1)
def test_resuming_a_prepared_jev_binding_does_not_repeat_inference(setup, gateway, monkeypatch):
    from mobe.core.app.application.model_binding.configure.service import launchable

    app, agent, *_ = setup
    runtime, _ = gateway_binding(app, {'name': agent.actor}, supports=launchable)
    probes = []
    app.model_provider.probe_decision_model = probes.append
    selection = {'harness': 'jev', 'mode': 'headless', 'model': 'typesafe/jev-preview'}
    with monkeypatch.context() as patch:
        def interrupt(_operation):
            raise OSError('fixture interrupted after prepare')
        patch.setattr(runtime, '_apply', interrupt)
        with pytest.raises(OSError):
            runtime.configure_selection('decision', 0, 1, selection)
    assert runtime.status().pending is not None
    runtime.configure_selection('decision', 0, 1, selection)
    assert probes == [selection['model']]


def test_jev_probes_once_and_fences_the_revision_during_prepare(setup, gateway):
    from mobe.core.app.application.model_binding.configure.service import launchable
    from mobe.core.runtime.ports import DecisionModelExecution

    app, agent, *_ = setup
    runtime, models = gateway_binding(app, {"name": agent.actor}, supports=launchable)
    ident = "typesafe/jev-latest"
    selection = {"harness": "jev", "mode": "headless", "model": ident}
    probes = []
    app.model_provider.probe_decision_model = probes.append
    with pytest.raises(DaemonRequestError) as exc:
        runtime.configure_selection("interactive", 0, 1, {**selection, "mode": "interactive"})
    assert exc.value.code == "MODEL_COMBINATION_UNSUPPORTED"
    first = runtime.configure_selection("create", 0, 1, selection)

    runtime.configure_selection("create", 0, 1, selection)
    assert probes == [ident]

    def change_during_preparation(requested):
        runtime.configure_selection("change", 1, 2, selection)
        return DecisionModelExecution(requested, "http://127.0.0.1:9", "synthetic")

    app.model_provider.prepare_decision_model = change_during_preparation
    with pytest.raises(DaemonRequestError, match="revision-mismatch"):
        models.prepare_launch(runtime, first.binding_ref, 1)


def test_public_jev_configuration_reports_sanitized_refusal_and_replays(setup, gateway, tmp_path):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    app, agent, *_ = setup
    app.mobe_home = tmp_path
    params = {"name": agent.actor, "operationId": "select", "expectedBindingRevision": 0,
              "expectedCellRevision": 1,
              "configuration": {"harness": "jev", "mode": "headless", "model": "typesafe/jev-preview"}}

    def invoke(action, body):
        return METHOD_REGISTRY.invoke(app, "agent.model." + action, body, trusted_message_origin="ipc")

    def deny(_):
        raise ModelProviderError("private upstream detail", gateway_status=429)

    app.model_provider.probe_decision_model = deny
    with pytest.raises(DaemonRequestError) as caught:
        invoke("configure", params)
    assert caught.value.code == "SERVICE_UNAVAILABLE"
    assert caught.value.data == {"phase": "validate", "reason": "gateway-refused", "gatewayStatus": 429}
    assert "private upstream detail" not in str(caught.value)
    assert invoke("status", {"name": agent.actor})["binding"] is None
    probes = []
    app.model_provider.probe_decision_model = probes.append
    saved = invoke("configure", params)["binding"]
    assert saved["configuration"]["model"] == "typesafe/jev-preview"
    assert invoke("configure", params)["binding"] == saved
    assert invoke("status", {"name": agent.actor})["binding"] == saved
    assert probes == ["typesafe/jev-preview"]


@pytest.mark.parametrize("harness", ["pi", "claude", "codex"])
@pytest.mark.parametrize("mode", ["interactive", "headless"])
def test_public_logical_configuration_round_trip(setup, gateway, tmp_path, harness, mode):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    app, agent, *_ = setup
    app.mobe_home = tmp_path
    target = {"name": agent.actor}
    selection = {"harness": harness, "mode": mode, "model": "group/work"}
    request = {**target, "operationId": "select", "expectedBindingRevision": 0,
               "expectedCellRevision": 1, "configuration": selection}

    def invoke(action, body):
        return METHOD_REGISTRY.invoke(app, "agent.model." + action, body, trusted_message_origin="ipc")

    saved = invoke("configure", request)
    configuration = saved["binding"]["configuration"]
    assert configuration == {**selection, "schemaVersion": 2, "intentDigest": configuration["intentDigest"]}
    assert saved["binding"]["bindingRevision"] == 1 and saved["cell"]["intentMatches"]
    assert invoke("status", target)["binding"] == saved["binding"]
    assert invoke("configure", request) == saved
    missing = {**request, "operationId": "missing", "expectedBindingRevision": 1,
               "expectedCellRevision": saved["cell"]["revision"],
               "configuration": {**selection, "model": "group/missing"}}
    with pytest.raises(DaemonRequestError) as caught:
        invoke("configure", missing)
    assert caught.value.code == "TARGET_NOT_FOUND"
    assert caught.value.data == {"phase": "validate", "reason": "model-not-found"}
    assert invoke("status", target)["binding"] == saved["binding"]


def test_explicit_stop_releases_codex_resume_intent_and_keeps_binding_and_history(rig, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from mobe.core.app.composition.cells.agents import attach_agent_cells
    from mobe.core.runtime.ports.interface import binding_directory
    from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime

    app, launcher = rig
    target = {"name": "chooser"}
    fs, _ = org_fs(f"user:{app.owner}")
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=fs))
    app._cell_runtime, _ = runtime(tmp_path, fs)
    registrar = attach_agent_cells(app, app._cell_runtime)
    app._agent_cell_registrar = registrar
    app._agent_cells_detach = registrar.detach
    app.handle("agent.create", {**target, "harness": "codex"})
    app.model_provider = Provider()
    status = app.handle("agent.model.status", target, _trusted_message_origin="ipc")
    configured = app.handle("agent.model.configure", {
        **target, "operationId": "select", "expectedBindingRevision": 0,
        "expectedCellRevision": status["cell"]["revision"],
        "configuration": {"harness": "codex", "mode": "headless", "model": "group/work"},
    }, _trusted_message_origin="ipc")
    start = {**target, "harness": "codex", "mode": "headless", "cwd": app.test_workspace}
    assert app.handle("agent.start", start)["running"]
    saved, _, process = launcher.launches[-1]
    process.session_ref = "old-id"
    app._harnesses.reconcile_session_refs()
    assert app.desired_state.load().harnesses[0].session_ref == "old-id"
    root = binding_directory(saved, app._agent_registry.home_receipt(saved.name).path)
    other = root / "sessions/rollout-unrelated.jsonl"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("history")
    assert app.handle("down", {"target": "chooser", "agentsOnly": True, "all": False})["removed"]
    assert not app.desired_state.load().harnesses
    assert app.handle("agent.model.status", target, _trusted_message_origin="ipc")["binding"] == configured["binding"]
    assert app.handle("agent.start", start)["running"]
    fresh = launcher.launches[-1][0]
    assert fresh.session_ref is None
    assert fresh.model_binding == saved.model_binding
    assert other.read_text() == "history"


def test_agent_start_requires_and_uses_saved_jev_binding(rig):
    app, launcher = rig
    app.handle("agent.create", {"name": "chooser"})
    start = {"name": "chooser", "harness": "jev", "cwd": app.test_workspace}
    with pytest.raises(DaemonRequestError, match="agent.model.configure"):
        app.handle("agent.start", start)
    assert not launcher.launches
    probes = []
    app.model_provider = Provider()
    app.model_provider.probe_decision_model = probes.append
    status = app.handle("agent.model.status", {"name": "chooser"}, _trusted_message_origin="ipc")
    model = "typesafe/jev-preview"
    app.handle("agent.model.configure", {
        "name": "chooser", "operationId": "first", "expectedBindingRevision": 0,
        "expectedCellRevision": status["cell"]["revision"],
        "configuration": {"harness": "jev", "mode": "headless", "model": model},
    }, _trusted_message_origin="ipc")
    assert app.handle("agent.start", start)["running"]
    assert launcher.launches[-1][0].model == model
    assert launcher.launches[-1][0].model_binding["bindingRevision"] == 1
    assert probes == [model]
    assert app.model_provider.lookups == 0


PROBLEMS = [
    ("not-installed", None, "SERVICE_UNAVAILABLE", "gateway-unavailable"),
    ("not-running", None, "SERVICE_UNAVAILABLE", "gateway-unavailable"),
    ("unknown", None, "SERVICE_UNAVAILABLE", "gateway-unavailable"),
    ("no-models", (), "TARGET_NOT_FOUND", "model-not-found"),
]


def _assert_names_the_problem(caught, method, phase, problem, code, reason):
    from jsonschema import Draft202012Validator

    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
    from mobe.error import codes

    assert caught.value.code == code
    assert caught.value.data == {"phase": phase, "reason": reason, "problem": problem}
    assert codes.MAGPIE_PROBLEMS[problem] in str(caught.value)
    [declared] = [error for error in METHOD_REGISTRY.get(method).spec.errors if error.code == code]
    Draft202012Validator(declared.data_schema).validate(caught.value.data)


@pytest.mark.parametrize(("problem", "models", "code", "reason"), PROBLEMS)
def test_saving_a_model_names_the_problem_and_changes_nothing(
    setup, gateway, tmp_path, problem, models, code, reason
):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    app, agent, *_ = setup
    runtime, _, provider, _ = gateway
    app.mobe_home = tmp_path
    provider.models, provider.problem = models, problem
    before = runtime.cell.read()
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "agent.model.configure", {
            "name": agent.actor, "operationId": "select", "expectedBindingRevision": 0, "expectedCellRevision": 1,
            "configuration": {"harness": "pi", "mode": "headless", "model": "group/work"},
        }, trusted_message_origin="ipc")
    _assert_names_the_problem(caught, "agent.model.configure", "validate", problem, code, reason)
    assert runtime.cell.read() == before
    assert runtime.status().binding is None and not runtime.status().operations


def _chooser(app):
    """An Agent whose saved model comes from the gateway, and the start that uses it."""

    app.handle("agent.create", {"name": "chooser"})
    provider = app.model_provider = Provider()
    status = app.handle("agent.model.status", {"name": "chooser"}, _trusted_message_origin="ipc")
    app.handle("agent.model.configure", {
        "name": "chooser", "operationId": "first", "expectedBindingRevision": 0,
        "expectedCellRevision": status["cell"]["revision"],
        "configuration": {"harness": "codex", "mode": "headless", "model": "group/work"},
    }, _trusted_message_origin="ipc")
    return provider, {"name": "chooser", "harness": "codex", "mode": "headless", "cwd": app.test_workspace}


@pytest.mark.parametrize(("problem", "models", "code", "reason"), [
    row for row in PROBLEMS if row[0] != "not-running"
])
def test_starting_names_the_problem_before_the_agent_record_changes(rig, problem, models, code, reason):
    app, launcher = rig
    provider, start = _chooser(app)
    working, provider.models, provider.problem = provider.models, models, problem
    record, desired = app.agents.current("chooser"), app.desired_state.load()
    with pytest.raises(DaemonRequestError) as caught:
        app.handle("agent.start", start)
    _assert_names_the_problem(caught, "agent.start", "admission", problem, code, reason)
    assert not launcher.launches
    assert app.agents.current("chooser") == record
    assert app.desired_state.load() == desired
    provider.models = working
    assert app.handle("agent.start", start)["running"]
    assert len(launcher.launches) == 1


SERVICE_MANAGER = "mobe.core.app.application.model_binding.configure.service.user_service_manager"


def test_a_stopped_gateway_is_left_to_the_launch(rig, monkeypatch):
    monkeypatch.setattr(SERVICE_MANAGER, lambda: "systemd")
    app, launcher = rig
    provider, start = _chooser(app)
    provider.models, lookups = None, provider.lookups
    assert app.handle("agent.start", start)["running"]
    assert len(launcher.launches) == 1
    assert provider.lookups == lookups + 1


def test_a_stopped_gateway_nobody_can_start_refuses_before_the_agent_record_changes(rig, monkeypatch):
    monkeypatch.setattr(SERVICE_MANAGER, lambda: None)
    app, launcher = rig
    provider, start = _chooser(app)
    provider.models, provider.guidance = None, "Open it first."
    record, desired = app.agents.current("chooser"), app.desired_state.load()
    with pytest.raises(DaemonRequestError, match="Open it first.") as caught:
        app.handle("agent.start", start)
    assert caught.value.code == "SERVICE_UNAVAILABLE"
    assert caught.value.data == {"phase": "admission", "reason": "gateway-unavailable", "problem": "not-running"}
    assert not launcher.launches
    assert app.agents.current("chooser") == record
    assert app.desired_state.load() == desired


@pytest.mark.parametrize(("problem", "models", "code", "reason"), PROBLEMS)
def test_a_launch_that_cannot_use_the_gateway_names_the_problem(
    real_rig, monkeypatch, problem, models, code, reason
):
    """The gateway is stopped at the check; what the launch then finds reaches the caller."""

    from mobe.core.app.application.model_binding.configure.service import launchable

    monkeypatch.setattr(SERVICE_MANAGER, lambda: "systemd")
    app, launcher = real_rig
    provider, start = _chooser(app)
    provider.models = None

    def launch(spec):
        provider.models, provider.problem = models, problem
        runtime, gateway = gateway_binding(app, {"name": spec.name}, supports=launchable)
        binding = spec.model_binding
        gateway.prepare_launch(runtime, binding["bindingRef"], binding["bindingRevision"])
        pytest.fail("the launch went on without a model")

    monkeypatch.setattr(launcher, "start", launch)
    with pytest.raises(DaemonRequestError) as caught:
        app.handle("agent.start", start)
    _assert_names_the_problem(caught, "agent.start", "admission", problem, code, reason)


@pytest.mark.parametrize("running", ["background", "terminal"])
def test_starting_a_running_agent_answers_as_before_without_asking_the_gateway(rig, running):
    app, launcher = rig
    provider, start = _chooser(app)
    if running == "background":
        assert app.handle("agent.start", start)["running"]
    else:
        app._agent_liveness.bind(
            app.agents.require("chooser").uri, harness="codex", runtime="interactive", session_id="s1")

    def refused():
        with pytest.raises(DaemonRequestError) as caught:
            app.handle("agent.start", start)
        return caught.value.code, str(caught.value), caught.value.data

    before = refused()
    assert before[0] == "AGENT_ALREADY_RUNNING"
    record, desired = app.agents.current("chooser"), app.desired_state.load()
    launches, lookups = len(launcher.launches), provider.lookups
    for provider.problem in ("not-installed", "not-running"):
        provider.models = None
        assert refused() == before
    assert (len(launcher.launches), provider.lookups) == (launches, lookups)
    assert app.agents.current("chooser") == record
    assert app.desired_state.load() == desired


@pytest.mark.parametrize(("change", "code"), [
    ("program", "HARNESS_BINARY_MISSING"),
    ({"cwd": "relative"}, "INVALID_ARGUMENT"),
    ("folder", "HARNESS_CWD_MISSING"),
    ({"sessionRef": "another-model"}, "MODEL_RESUME_MISMATCH"),
])
def test_every_other_refusal_comes_before_the_gateway_is_asked(rig, monkeypatch, change, code):
    app, launcher = rig
    provider, start = _chooser(app)
    if change == "program":
        monkeypatch.setattr("shutil.which", lambda name: None)
    elif change == "folder":
        start["cwd"] += "/missing"
    else:
        start |= change
    provider.models, provider.problem = None, "not-installed"
    record, desired, lookups = app.agents.current("chooser"), app.desired_state.load(), provider.lookups
    with pytest.raises(DaemonRequestError) as caught:
        app.handle("agent.start", start)
    assert caught.value.code == code
    assert provider.lookups == lookups
    assert not launcher.launches
    assert app.agents.current("chooser") == record
    assert app.desired_state.load() == desired


def test_an_agent_without_a_gateway_model_starts_without_asking_the_gateway(rig):
    app, launcher = rig
    provider = app.model_provider = Provider()
    provider.models = None
    assert app.handle("agent.start", {"name": "direct", "harness": "claude", "cwd": app.test_workspace})["running"]
    assert len(launcher.launches) == 1
    assert provider.lookups == 0


def test_turn_generation_uses_runtime_selection_and_existing_port(gateway, setup):
    from functools import partial

    from mobe.core.app.application.model_binding import session_models
    from mobe.core.app.session_plugins import (
        GatewayRecapGenerator, RecapGenerationRequest, SessionPluginConfig, VisibleMessage,
    )
    from mobe.core.runtime.ports import ChatCompletion, ModelProviderPort

    runtime, _, port, _ = gateway
    calls = []

    def complete(model_id, messages, *, temperature):
        assert [item.speaker.value for item in messages] == ["system", "user"]
        calls.append(model_id)
        return ChatCompletion("recap")

    port.complete_chat = complete
    assert callable(ModelProviderPort.complete_chat)
    app, agent, *_ = setup
    app.node_id = "node"
    generate = GatewayRecapGenerator(partial(session_models, app))
    request = RecapGenerationRequest(
        f"agent:{agent.owner}:node:{agent.actor}", "group", None, (),
        (VisibleMessage("m1", "reader", "New item", 1, private=False),), SessionPluginConfig(),
    )
    assert generate(request) is None
    assert not calls
    runtime.configure_selection("recap", 0, 1, {"harness": "pi", "model": "group/work", "mode": "headless"})
    assert generate(request).body == "recap"
    assert calls == ["group/work"]


def test_completion_cannot_escape_a_mid_call_agent_rebind(gateway):
    from mobe.core.runtime.ports import ChatCompletion

    runtime, models, port, _ = gateway
    first = {"harness": "pi", "mode": "headless", "model": "group/work"}
    runtime.configure_selection("initial", 0, 1, first)

    def rebind(model, turns, *, temperature):
        assert model == first["model"]
        runtime.configure_selection("change", 1, 2, first | {"model": "group/other"})
        return ChatCompletion("obsolete result")

    port.complete_chat = rebind
    with pytest.raises(DaemonRequestError) as conflict:
        models.complete_chat(runtime, [], temperature=0.2)
    assert conflict.value.code == "MODEL_CONFIGURATION_CONFLICT"


def _refused_terminal_mode(caught):
    assert caught.value.code == "MODEL_COMBINATION_UNSUPPORTED"
    assert caught.value.data == {"phase": "admission", "reason": "mode"}
    assert str(caught.value).startswith("Windows does not support terminal Agents")


@pytest.mark.parametrize("harness", ["pi", "claude", "codex"])
def test_saving_terminal_mode_where_unsupported_changes_nothing(setup, gateway, monkeypatch, tmp_path, harness):
    """#2772: refused before any read or write; background mode still saves with the same operation."""

    from mobe.core.app.application.model_binding import admission
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    app, agent, *_ = setup
    runtime, _, provider, _ = gateway
    app.mobe_home = tmp_path
    monkeypatch.setattr(admission, "terminal_agents_supported", lambda: False, raising=False)
    before = runtime.cell.read()

    def configure(mode):
        return METHOD_REGISTRY.invoke(app, "agent.model.configure", {
            "name": agent.actor, "operationId": "select", "expectedBindingRevision": 0, "expectedCellRevision": 1,
            "configuration": {"harness": harness, "mode": mode, "model": "group/work"},
        }, trusted_message_origin="ipc")

    with pytest.raises(DaemonRequestError) as caught:
        configure("interactive")
    _refused_terminal_mode(caught)
    assert provider.lookups == 0
    assert runtime.cell.read() == before
    assert runtime.status().binding is None and not runtime.status().operations
    assert configure("headless")["binding"]["configuration"]["mode"] == "headless"


@pytest.mark.parametrize("headless", [True, False])
def test_saved_terminal_mode_gives_the_same_refusal_at_start(setup, gateway, monkeypatch, headless):
    from mobe.core.app.application.model_binding import admission
    from mobe.core.app.application.model_binding.configure.service import launchable
    from mobe.kernel import HarnessLaunchSpec

    app, agent, *_ = setup
    runtime, _ = gateway_binding(app, {"name": agent.actor}, supports=launchable)
    runtime.configure_selection("saved", 0, 1, {"harness": "claude", "mode": "interactive", "model": "group/work"})
    monkeypatch.setattr(admission, "terminal_agents_supported", lambda: False, raising=False)
    with pytest.raises(DaemonRequestError) as caught:
        admission.pin(app, HarnessLaunchSpec("claude", agent.actor, headless))
    _refused_terminal_mode(caught)
