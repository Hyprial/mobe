"""S1 uses an isolated Cell and durable store with a deterministic provider port."""

import pytest

from mobe.core.app.application.model_binding.configure.service import gateway_binding
from mobe.core.runtime.agent.interface import logical_configuration
from mobe.core.runtime.ports import ModelExecution, ModelProviderError
from mobe.kernel import DaemonRequestError
from .test_coordinator import setup as setup


class Provider:
    def __init__(self):
        self.models = ("group/work", "group/other")
        self.lookups = 0
        self.on_prepare = None

    def list_models(self):
        self.lookups += 1
        if self.models is None:
            raise ModelProviderError("gateway_offline")
        return self.models

    def prepare_model(self, model_id):
        if model_id not in self.list_models():
            raise ModelProviderError("model_not_found")
        if self.on_prepare:
            self.on_prepare()
        return ModelExecution(model_id, "http://127.0.0.1:9876")


@pytest.fixture
def gateway(setup):
    app, agent, _, _, _ = setup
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


def test_saved_logical_binding_alone_has_no_worker_launch_intent(setup, gateway, tmp_path):
    from mobe.core.app.application.model_binding.facts import launch_row

    app, agent, *_ = setup
    runtime, _, _, selection = gateway
    runtime.configure("create", 0, 1, selection)
    agent.cwd = str(tmp_path)
    assert launch_row(app, agent, agent.uri, None) is None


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
    from mobe.core.app.state_persistence.impl.desired_state_io import _assert_immutable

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
