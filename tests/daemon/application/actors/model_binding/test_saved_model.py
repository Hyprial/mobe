"""A saved model through the shared launch paths, with a real store and a stand-in Cell."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.application.model_binding.admission import intent_digest, pin
from mobe.core.app.application.netendpoints.endpoints import compose_daemon_worker_launch
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.composition.views import harness_launch_projection
from mobe.core.domain.cells.model import Cell, CellBinding, CellMember, CellScope
from mobe.core.edge.adapters.harness.pi.bindings.errors import PiModelBindingError
from mobe.core.runtime.harness.actor.contracts import _launch_projection, _launch_spec
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from .test_destroy import app as app
from tests.daemon.application.actors.model_configuration.test_gateway import Provider
from tests.daemon.cells.runtime.cell_runtime_support import authority_for
from tests.identity.agents.home.roots.lifecycle.support import _isolated_environment as _isolated_environment


@pytest.fixture
def configured(app, monkeypatch):
    agent = app.agents.require("worker")
    cell = Cell(
        agent.cell_id,
        "agent",
        authority_for("user:owner"),
        CellScope.owner(),
        CellBinding.subject(agent.agent_id),
        members=(CellMember(agent.uri, "harness"),),
        params={"cell.members": {agent.uri: {"kind": "pi", "model": "group/work"}}},
    )
    runtime = SimpleNamespace(
        lookup=lambda _id: cell, health=lambda: SimpleNamespace(source_stale=False),
        identity=SimpleNamespace(authority=cell.authority),
    )
    store = app.desired_state.model_binding_store
    operation = store.prepare(agent.agent_id, agent.uri, "configure", 0, {
        "schemaVersion": 2, "model": "group/work", "harness": "pi",
        "intentDigest": intent_digest(agent.uri, "pi", "group/work"),
    })
    store.finalize(agent.agent_id, agent.uri, "configure", operation.request_digest, 0)
    channel = SimpleNamespace(actor=agent.uri, runtime_context=None, identity_environment=dict)
    with monkeypatch.context() as patch:
        patch.setattr(app, "_cell_runtime", runtime)
        patch.setattr(app, "model_provider", Provider(), raising=False)
        yield app, channel, pin(app, HarnessLaunchSpec("pi", "worker")), cell


def compose(configured, spec=None):
    app, channel, original, _ = configured
    return compose_daemon_worker_launch(
        registry=app._agent_registry, mobe_home=app.mobe_home, spec=spec or original,
        channel=channel, environ={}, app=app,
    )


@pytest.mark.parametrize("changes", [{"model": "other"}, {"model_provider": "deepseek"}, {"model_binding": None}])
def test_restore_refuses_override_or_missing_binding_snapshot(configured, changes):
    assert compose(configured).model_execution.model_id == "group/work"
    with pytest.raises(DaemonRequestError):
        compose(configured, replace(configured[2], **changes))


def test_changed_cell_model_refuses_before_the_environment_is_built(configured, monkeypatch):
    import mobe.identity as identity

    app, _, _, cell = configured
    app._cell_runtime.lookup = lambda _id: replace(
        cell, params={"cell.members": {cell.members[0].ref: {"kind": "pi", "model": "other"}}}, revision=2,
    )
    monkeypatch.setattr(identity, "compose_worker_child_launch", lambda **_: pytest.fail("must refuse first"))
    with pytest.raises(DaemonRequestError) as error:
        compose(configured)
    assert error.value.data == {"phase": "bind", "reason": "cell-intent-mismatch"}


def test_bound_launch_without_composition_cannot_use_ambient_fallback(configured):
    started = []
    launcher = HarnessLauncher(
        interactive_connectors={"pi": lambda *args: started.append(args)},
        python_delivery_gate=python_worker_delivery_gate,
    )
    with pytest.raises(PiModelBindingError) as error:
        launcher.start(configured[2])
    assert error.value.code == "MODEL_AUTH_UNAVAILABLE"
    assert started == []


def test_binding_survives_each_actor_projection_and_payload():
    ref = {"bindingRef": "binding-1", "bindingRevision": 3}
    spec = HarnessLaunchSpec("pi", "worker", model_binding=ref)
    for projection in (harness_launch_projection(spec), _launch_projection(spec)):
        restored = _launch_spec(projection)
        assert restored.model_binding == ref
        assert projection.to_payload()["modelBinding"] == ref
        payload = projection.to_payload()
        payload["modelBinding"]["bindingRevision"] = 9
        assert projection.to_payload()["modelBinding"] == ref


def test_another_model_at_start_names_the_saved_one_and_the_next_step(configured):
    with pytest.raises(DaemonRequestError) as error:
        pin(configured[0], HarnessLaunchSpec("pi", "worker", model="other/model"))

    assert error.value.code == "MODEL_COMBINATION_UNSUPPORTED"
    assert error.value.data == {"phase": "admission", "reason": "model-mismatch"}
    assert str(error.value) == (
        "This member's saved model is the Magpie model group/work; it cannot be started with other/model. "
        "To use the saved model, start it again without choosing a model. "
        "To start it with other/model, change the saved model first, then start it again."
    )


@pytest.mark.parametrize(("changes", "code", "reason"), [
    ({"model_provider": "deepseek"}, "MODEL_COMBINATION_UNSUPPORTED", "runtime-option"),
    ({"harness": "codex"}, "MODEL_COMBINATION_UNSUPPORTED", "runtime-option"),
    ({"model": "other/model", "model_binding": True}, "MODEL_RESUME_MISMATCH", "model-mismatch"),
])
def test_the_other_refusals_keep_their_text(configured, changes, code, reason):
    app, _, pinned, _ = configured
    if changes.get("model_binding") is True:
        changes = {**changes, "model_binding": pinned.model_binding}
    spec = replace(HarnessLaunchSpec("pi", "worker"), **changes)

    with pytest.raises(DaemonRequestError) as error:
        pin(app, spec)

    assert (error.value.code, str(error.value)) == (code, f"{code}: admission/{reason}")
