"""Save test models through the same configuration transaction as an operator."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from mobe.core.app.application.actors.cell_admin.service import get_agent_cell, update_agent_cell
from mobe.core.app.application.model_binding.configure.service import handle
from mobe.core.app.composition.cells import cell_runtime
from mobe.core.app.composition.cells.reconcile import launch_member_name
from mobe.core.runtime.ports import ModelExecution, ModelProviderError
from mobe.core.runtime.ports.interface import binding_directory
from tests.daemon.cells.runtime.cell_runtime_support import org_fs

MODEL = "group/work"


class Provider:
    def __init__(self, models=(MODEL, "group/other")):
        self.models = models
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


def request(app, method, params):
    return app.handle(method, params, _trusted_message_origin="ipc")


def child_environment(app, spec, worker, *, base=None):
    """Compose a test launch environment using the saved model and the test worker's identity."""
    from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, build_complete_child_environment

    execution = app.model_provider.prepare_model(spec.model)
    home = app._agent_registry.home_receipt(spec.name).path
    generated = {**worker.identity_environment(), "MOBE_AGENT_DIR": str(home)}
    return ChildEnvironmentLaunch(
        environment=build_complete_child_environment(base=base or {}, generated=generated),
        actor=worker.actor,
        model_execution=execution,
    )


def configure_cells(app, monkeypatch, files=None):

    if files is None:
        files, _ = org_fs(f"user:{app.owner}")
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=files))
    app.model_provider = Provider()
    return cell_runtime(app)


def select_model(app, target, harness, model=MODEL):
    """Save and check the recorded intent, including before the request router is ready."""
    runtime = cell_runtime(app)
    assert runtime is not None
    name = target.get("name")
    agent = None if name is None else app.agents.get(name)
    registrar = getattr(app, "_agent_cell_registrar", None)
    if agent is not None and registrar is not None and runtime.lookup(agent.cell_id) is None:
        registrar.settle(agent.actor)

    def model_request(method, params):
        if (
            getattr(app, "_inbox", None) is not None
            and getattr(app, "_presence", None) is not None
            and callable(getattr(app, "handle", None))
        ):
            return request(app, f"agent.model.{method}", params)
        return handle(app, method, params)

    prior = model_request("status", target)
    saved = prior["binding"]
    if saved and (saved["configuration"]["harness"], saved["configuration"]["model"]) == (harness, model):
        assert prior["cell"]["intentMatches"] is True
        return saved
    result = model_request("configure", {
        **target, "operationId": uuid4().hex,
        "expectedBindingRevision": 0 if saved is None else saved["bindingRevision"],
        "expectedCellRevision": prior["cell"]["revision"],
        "configuration": {"harness": harness, "model": model},
    })
    assert result["cell"]["intentMatches"] is True
    return result["binding"]


def save_agent_model(app, name, harness, *, cwd=None, model=MODEL):
    """Set up a bound own member for a test whose focus is what happens after selection."""
    if app.agents.get(name) is None:
        params = {"name": name, "preferredHarness": harness}
        if cwd is not None:
            params["cwd"] = str(cwd)
        assert request(app, "agent.create", params)["ok"]
    return select_model(app, {"name": name}, harness, model)


def bind_launch(app, spec, model=MODEL):
    """Prepare a saved binding and pin it on a row the test will insert for restore."""
    agent = app.agents.get(spec.name)
    assert agent is not None
    member = launch_member_name(agent, spec)
    target = {"name": spec.name, "member": member}
    runtime = cell_runtime(app)
    assert runtime is not None
    registrar = getattr(app, "_agent_cell_registrar", None)
    if registrar is not None and runtime.lookup(agent.cell_id) is None:
        registrar.settle(agent.actor)
    cell = get_agent_cell(app, {"name": spec.name})["cell"]
    if not any(row["ref"] == member for row in cell["members"]):
        assert update_agent_cell(app, {
            "name": spec.name, "expectedRevision": cell["revision"],
            "members": [*cell["members"], {"ref": member, "role": "harness"}],
        })["ok"]
    saved = select_model(app, target, spec.harness, model)
    return replace(spec, model=model, model_provider=None,
                   model_binding={key: saved[key] for key in ("bindingRef", "bindingRevision")})


def bound_session_root(app, spec):
    return binding_directory(spec, app._agent_registry.home_receipt(spec.name).path)


def write_bound_session(root, harness, ref, cwd, *, name="1"):
    from mobe.core.edge.adapters.harness.pi.session import pi_session_id
    from mobe.core.engine.transfer.archive.session_files import claude_session_target

    cwd = str(cwd)
    if harness == "claude":
        path = claude_session_target(root / "claude", cwd, ref)
        record = {}
    elif harness == "codex":
        path = root / "sessions" / f"rollout-{name}-{ref}.jsonl"
        record = {"type": "session_meta", "payload": {"id": ref, "cwd": cwd, "source": "cli"}}
    else:
        assert harness == "pi"
        native_id = pi_session_id(ref)
        path = root / "sessions" / f"{name}_{native_id}.jsonl"
        record = {"type": "session", "version": 3, "id": native_id, "cwd": str(Path(cwd).resolve())}
    for folder in reversed([folder for folder in path.parents if not folder.exists()]):
        folder.mkdir(mode=0o700)
    path.write_text(json.dumps(record) + "\n")
    path.chmod(0o600)
    return path
