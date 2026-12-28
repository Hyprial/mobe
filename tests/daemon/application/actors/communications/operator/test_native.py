"""Hand back to a configured native member without exposing or clearing its model."""

from types import SimpleNamespace
import shutil

import pytest

from mobe.core.app.composition.cells.agents import attach_agent_cells
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.application.actors.model_configuration.test_gateway import Provider
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from .rig import supervised as supervised, status
from .support import operator as operator
from .test_switch import connected, start, switch


@pytest.fixture
def configured(supervised, monkeypatch, tmp_path):
    rig = supervised
    app = rig.app
    fs, _ = org_fs(f"user:{app.owner}")
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=fs))
    app._cell_runtime, _ = runtime(tmp_path, fs)
    registrar = attach_agent_cells(app, app._cell_runtime)
    app._agent_cell_registrar = registrar
    app._agent_cells_detach = registrar.detach
    app.model_provider = Provider()
    app.handle("agent.create", {"name": "foo", "harness": "claude"})
    revision = binding(app)["cell"]["revision"]
    app.handle("agent.model.configure", {
        "name": "foo", "operationId": "select-native", "expectedBindingRevision": 0,
        "expectedCellRevision": revision,
        "configuration": {"harness": "claude", "mode": "interactive", "model": "group/work"},
    }, _trusted_message_origin="ipc")
    return rig


def binding(app):
    return app.handle("agent.model.status", {"name": "foo"}, _trusted_message_origin="ipc")


def takeover(version):
    return {"name": "foo", "mode": "interactive", "harness": "claude", "model": "group/work",
            "connector": {"replace": True, "operation": "native", "version": version, "bindingRevision": 1}}


def test_external_start_keeps_the_model_without_loading_it_and_native_rechecks_it(configured):
    rig = configured
    app = rig.app
    previous = binding(app)
    agent = app.agents.require("foo")
    app.model_provider.models = ()
    before = app.model_provider.lookups
    version = start(rig)
    assert app.model_provider.lookups == before
    assert binding(app)["binding"] == previous["binding"]
    with connected(rig) as (old, _):
        with pytest.raises(DaemonRequestError):
            app.start_agent(takeover(version))
        assert app.model_provider.lookups > before
        assert old.reachable() and status(rig)["state"] == "online"
        assert not rig.supervisor.removed and not rig.launcher.launches
        app.model_provider.models = ("group/work",)
        assert app.start_agent(takeover(version))["ok"]
        assert not old.reachable()
    assert len(rig.supervisor.removed) == 1 and not rig.supervisor.rows
    assert status(rig)["state"] == "native"
    assert binding(app)["binding"] == previous["binding"]
    assert app.agents.require("foo").uri == agent.uri
    desired, = app.desired_state.load().harnesses
    assert desired.harness == "claude" and desired.model == "group/work"
    assert desired.connector_version is None
    assert len(rig.launcher.launches) == 1
    assert app.start_agent(takeover(version))["ok"]
    assert len(rig.launcher.launches) == 1


@pytest.mark.parametrize("change", ["binary", "model", "gone", "version", "revision", "no-choice", "host"])
def test_bad_native_target_preserves_the_current_host(configured, monkeypatch, change):
    rig = configured
    app = rig.app
    version = start(rig)
    request = takeover(version)
    match change:
        case "binary":
            monkeypatch.setattr(shutil, "which", lambda *a, **kw: None)
        case "model":
            request["model"] = "group/other"
        case "gone":
            app.model_provider.models = ("group/other",)
        case "version":
            request["connector"]["version"] = "x"
        case "revision":
            request["connector"]["bindingRevision"] = 2
        case "no-choice":
            request.pop("connector")
        case "host":
            request["harness"] = "codex"
    with connected(rig) as (old, _):
        with pytest.raises(DaemonRequestError):
            app.start_agent(request)
        assert old.reachable() and status(rig)["state"] == "online"
        assert not rig.supervisor.removed and not rig.launcher.launches


def test_running_native_member_is_stopped_before_first_commission(configured):
    rig = configured
    app = rig.app
    native = takeover(None)
    native.pop("connector")
    assert app.start_agent(native)["ok"]
    agent = app.agents.require("foo")
    assert rig.launcher.launches[-1][-1].running
    request = switch(rig, None)
    assert app.start_agent(request)["accepted"]
    assert not rig.launcher.launches[-1][-1].running
    assert len(rig.supervisor.rows) == 1 and app.agents.require("foo").uri == agent.uri


def test_takeover_releases_the_binding_rebuilt_on_daemon_restart(configured):
    rig = configured
    version = start(rig)
    app = rig.app
    uri = app.agents.require("foo").uri
    app._release_agent_binding(uri)
    app._seed_agent_bindings()
    assert app._agent_liveness.binding(uri).operation_id is None
    assert app.start_agent(takeover(version))["ok"]
    assert app._agent_liveness.binding(uri).harness == "claude"


@pytest.mark.parametrize(("models", "code", "reason"), [
    ((), "TARGET_NOT_FOUND", "model-not-found"),
    (("group/other",), "TARGET_NOT_FOUND", "model-not-found"),
    (None, "SERVICE_UNAVAILABLE", "gateway-unavailable"),
])
def test_refused_native_handover_preserves_the_declared_launch_error(configured, models, code, reason):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    version = start(configured)
    app = configured.app
    app.model_provider.models = models
    with connected(configured) as (old, _):
        with pytest.raises(DaemonRequestError) as failure:
            METHOD_REGISTRY.invoke(app, "agent.start", takeover(version), trusted_message_origin="ipc")
        assert failure.value.code == code
        assert failure.value.data["phase"] == "admission"
        assert failure.value.data["reason"] == reason
        assert old.reachable() and not configured.supervisor.removed
