"""Receive through the registry, Cell registrar and state store with an offline gateway."""

from types import SimpleNamespace

import pytest

from mobe.core.app.application.model_binding.teleport import LandingState
from mobe.core.app.application.model_binding.admission import (
    saved_session_model,
    select,
)
from mobe.core.app.application.model_binding.configure.service import gateway_binding
from mobe.core.app.composition.cells.agents import AgentCellRegistrar
from mobe.core.edge.adapters.storage.bundle_stream.interface import unpack_stream
from mobe.core.engine.teleport.stream.sessions import TRANSCRIPT
from mobe.core.engine.transfer.archive.bundle import export_bundle
from mobe.core.engine.transfer.archive.session_files import claude_session_file
from mobe.core.runtime.agent.desired_state.store import DesiredStateStore
from mobe.core.runtime.ports import ModelProviderError
from mobe.core.runtime.ports.interface import binding_directory
from mobe.kernel import DaemonRequestError
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime
from ..stream.samples import make_home, stream
from ..support import teleport
from ..target.support import (
    AGENT,
    OWNER,
    SESSION,
    Packed,
    error_code,
    feed,
    manifest_digest,
    prepare_request,
    receive_request,
    target,
)
from .test_registry_host import (
    HOME_FILES,
    _host,
    _close_registries as _close_registries,
)


class Offline:
    def __init__(self):
        self.lookups = 0

    def prepare_model(self, model_id):
        self.lookups += 1
        raise ModelProviderError("gateway_offline")

    def list_models(self):
        self.lookups += 1
        raise ModelProviderError("gateway_offline")


@pytest.fixture
def landing(tmp_path):
    host, registry, home = _host(tmp_path)
    cells, _ = runtime(tmp_path / "cells", org_fs(f"user:{OWNER}")[0])
    registrar = AgentCellRegistrar(cells, registry, None)
    store = DesiredStateStore(tmp_path / "desired.json")
    app = SimpleNamespace(
        agents=registry,
        _agent_registry=registry,
        owner=OWNER,
        desired_state=store,
        _agent_cell_registrar=registrar,
        _cell_runtime=cells,
        model_provider=Offline(),
    )
    host._landing_state = LandingState(app)
    service = target().TeleportTargetService(
        host=host,
        receiver=teleport().StagingReceiver(teleport().staging_root(home)),
        unpack_stream=unpack_stream,
    )
    yield app, service, home
    service.close()
    registrar.detach()
    cells.close()


def prepare_stream(tmp_path, service, member=None):
    selection = {"harness": "claude", "model": "group/work", "transcript": {}}
    if member:
        selection["member"] = member
    source = make_home(tmp_path / "source", HOME_FILES)
    bundle = tmp_path / "bundle"
    export_bundle(
        source,
        bundle,
        owner=OWNER,
        actor=AGENT,
        source_machine="source",
        created_at="2026-12-06",
        session_refs=[SESSION],
        identity={"selection": selection},
        extra_files={TRANSCRIPT: (b'{"turn":1}\n', 0o600)},
    )
    result = stream().pack_bundle(bundle, tmp_path / "bundle.tar")
    packed = Packed(
        bundle, result.path, result.total, result.sha256, manifest_digest(bundle)
    )
    service.prepare(prepare_request())
    feed(service, "op-1", packed)
    return receive_request("op-1", packed, args=())


@pytest.mark.parametrize("member", [None, "reviewer"])
def test_receive_offline_then_prepare_explicit_resume(tmp_path, landing, member):
    app, service, home = landing
    request = prepare_stream(tmp_path, service, member)
    reply = service.receive(request)
    assert service.receive(request) == reply
    assert reply.session_ref == SESSION
    (row,) = app.desired_state.load().harnesses
    assert row.status == "stopped"
    assert row.member == (member or AGENT)
    binding = select(app, row)
    assert binding.binding_ref == row.model_binding["bindingRef"]
    assert binding.member_id == (member or reply.agent_uri)
    model = saved_session_model(app.desired_state.load().harnesses, row)
    assert model == "group/work"
    root = binding_directory(row, home / "agents" / AGENT)
    assert (
        claude_session_file(root / "claude", row.cwd, SESSION).read_bytes()
        == b'{"turn":1}\n'
    )
    assert not (home / "agents" / AGENT / TRANSCRIPT).exists()
    assert app.model_provider.lookups == 0
    runtime, models = gateway_binding(
        app, {"name": AGENT, "member": binding.member_id}, supports=lambda *_: True
    )
    with pytest.raises(DaemonRequestError) as failed:
        models.prepare_launch(
            runtime, binding.binding_ref, binding.binding_revision, resume_model=model
        )
    assert failed.value.code == "SERVICE_UNAVAILABLE"
    assert app.model_provider.lookups == 1


def test_rejected_stopped_write_removes_landed_binding_and_home(
    tmp_path, landing, monkeypatch
):
    app, service, home = landing
    request = prepare_stream(tmp_path, service)

    def fail(*args, **kwargs):
        raise OSError("stopped write unavailable")

    monkeypatch.setattr(app.desired_state, "upsert_harness", fail)
    assert error_code(service.receive, request) == "TELEPORT_LANDING_FAILED"
    assert not app.agents.exists(AGENT)
    assert not (home / "agents" / AGENT).exists()
    assert not app.desired_state.load().model_bindings
    assert not app.desired_state.load().harnesses
