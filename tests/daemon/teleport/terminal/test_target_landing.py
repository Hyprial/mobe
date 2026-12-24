# Decision record (file header; no inline comments by repository rule):
# - Verifies target prepare/receive refusal when TERMINAL_AGENT_TELEPORT_ENABLED
#   is off, and dormant landing (headless=False, status="running", interactive
#   LogicalConfiguration, transcript installation, Pi native-session cwd rewrite)
#   when TERMINAL_AGENT_TELEPORT_ENABLED is on.
# - The native Pi case uses Pi's real folder and runs the application's own
#   session check on the landed file; only the runtime context is a stand-in,
#   with the session folder from the same function production uses.
"""Target-side dormant landing tests for terminal agents."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import mobe.core.engine.teleport as teleport_pkg
from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.model_binding.admission import (
    saved_session_model,
    select,
)
from mobe.core.app.application.model_binding.teleport import LandingState
from mobe.core.app.composition.cells.agents import AgentCellRegistrar
from mobe.core.domain.cells.kinds.agent.registry._core import AgentRegistry
from mobe.core.edge.adapters.storage.bundle_stream.interface import unpack_stream
from mobe.core.engine.teleport import TeleportError
from mobe.core.engine.teleport.protocol import ReceiveRequest
from mobe.core.engine.teleport.stream.sessions import TRANSCRIPT
from mobe.core.engine.teleport.wiring.target import RegistryTargetHost
from mobe.core.engine.transfer.archive.bundle import export_bundle
from mobe.core.engine.transfer.archive.session_files import (
    claude_session_file,
    codex_rollout_file_in_session_root,
    pi_session_file_in_dir,
)
from mobe.core.runtime.agent.desired_state.store import DesiredStateStore
from mobe.core.runtime.ports import ModelProviderError
from mobe.core.runtime.ports.interface import AgentRuntimeContext, binding_directory
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime

from ..stream.samples import make_home, stream
from ..support import teleport
from ..target.support import (
    AGENT,
    NODE,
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
from ..wiring.test_registry_host import HOME_FILES


class _OfflineGateway:
    def __init__(self) -> None:
        self.lookups = 0

    def prepare_model(self, model_id: str):
        self.lookups += 1
        raise ModelProviderError("gateway_offline")

    def list_models(self):
        self.lookups += 1
        raise ModelProviderError("gateway_offline")


@pytest.fixture
def target_env(tmp_path: Path):
    home = tmp_path / "target-home"
    home.mkdir()
    registry = AgentRegistry(
        home / "agents.sqlite3", owner=OWNER, machine=NODE, mobe_home=home
    )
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
        model_provider=_OfflineGateway(),
    )
    host = RegistryTargetHost(
        node_id=NODE,
        owner=OWNER,
        registry=registry,
        mobe_home=home,
        runtime_available=lambda h: h in {"claude", "codex", "pi"},
        landing_state=LandingState(app),
    )
    service = target().TeleportTargetService(
        host=host,
        receiver=teleport().StagingReceiver(teleport().staging_root(home)),
        unpack_stream=unpack_stream,
    )
    try:
        yield app, service, home
    finally:
        service.close()
        registrar.detach()
        cells.close()
        registry.close()


def _logical_packed(
    tmp_path: Path, harness: str, session_ref: str
) -> tuple[Packed, bytes]:
    if harness == "claude":
        location: dict[str, str] = {}
        content = b'{"turn":1}\n'
    elif harness == "codex":
        location = {"rollout": f"2026/12/24/rollout-2026-12-24-{session_ref}.jsonl"}
        content = b'{"turn":1}\n'
    else:
        location = {"filename": f"2026-12-24_{session_ref}.jsonl"}
        header = {"type": "session", "id": session_ref, "cwd": "/old/source/workspace"}
        content = json.dumps(header).encode() + b'\n{"turn":1}\n'
    selection = {"harness": harness, "model": "group/work", "transcript": location}
    source = make_home(tmp_path / f"source-{harness}", HOME_FILES)
    bundle = tmp_path / f"bundle-{harness}"
    export_bundle(
        source,
        bundle,
        owner=OWNER,
        actor=AGENT,
        source_machine="node-a",
        created_at="2026-12-24T00:00:00Z",
        session_refs=[session_ref],
        identity={"selection": selection},
        extra_files={TRANSCRIPT: (content, 0o600)},
    )
    packed_tar = stream().pack_bundle(bundle, tmp_path / f"bundle-{harness}.tar")
    return (
        Packed(
            bundle,
            packed_tar.path,
            packed_tar.total,
            packed_tar.sha256,
            manifest_digest(bundle),
        ),
        content,
    )


def test_target_refuses_dormant_prepare_when_switch_is_off(target_env) -> None:
    _app, service, _home = target_env
    with pytest.raises(TeleportError) as caught:
        service.prepare(prepare_request("op-off", landing_mode="dormant"))
    assert caught.value.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert caught.value.message.endswith("does not accept terminal agents")
    assert service.state("op-off") is None


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_target_lands_terminal_agent_dormant_with_interactive_logical_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_env, harness: str
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    app, service, home = target_env
    packed, content = _logical_packed(tmp_path, harness, SESSION)

    prep_reply = service.prepare(
        prepare_request("op-term", harness=harness, landing_mode="dormant")
    )
    assert prep_reply.landing_mode == "dormant"
    feed(service, "op-term", packed)
    reply = service.receive(
        receive_request(
            "op-term",
            packed,
            harness=harness,
            args=(),
            landing_mode="dormant",
        )
    )
    assert reply.session_ref == SESSION

    (row,) = app.desired_state.load().harnesses
    assert row.headless is False
    assert row.status == "running"
    assert row.session_ref == SESSION
    assert row.cwd == str(home / "agents" / AGENT / "workspace")

    (resource,) = app.desired_state.load().lifecycle_resources
    assert resource.payload["headless"] is False

    binding = select(app, row)
    assert binding is not None
    assert binding.configuration.mode == "interactive"
    assert binding.configuration.model == "group/work"
    assert saved_session_model(app.desired_state.load().harnesses, row) == "group/work"
    assert app.model_provider.lookups == 0

    root = binding_directory(row, home / "agents" / AGENT)
    if harness == "claude":
        installed = claude_session_file(root / "claude", row.cwd, SESSION).read_bytes()
        assert installed == content
    elif harness == "codex":
        installed = codex_rollout_file_in_session_root(root / "sessions", SESSION).read_bytes()
        assert installed == content
    else:
        installed_path = pi_session_file_in_dir(root / "sessions", SESSION)
        first_line = installed_path.read_bytes().splitlines()[0]
        assert json.loads(first_line)["cwd"] == row.cwd
    assert not (home / "agents" / AGENT / TRANSCRIPT).exists()


def test_target_lands_native_pi_terminal_and_rewrites_session_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_env
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    app, service, home = target_env
    header = {"type": "session", "id": SESSION, "cwd": "/old/source/workspace"}
    pi_rel = f"state/pi/2026-12-24_{SESSION}.jsonl"
    pi_bytes = json.dumps(header).encode() + b'\n{"turn":1}\n'
    source = make_home(tmp_path / "source-native-pi", (*HOME_FILES, (pi_rel, pi_bytes, 0o600)))
    bundle = tmp_path / "bundle-native-pi"
    export_bundle(
        source,
        bundle,
        owner=OWNER,
        actor=AGENT,
        source_machine="node-a",
        created_at="2026-12-24T00:00:00Z",
        session_refs=[SESSION],
    )
    packed_tar = stream().pack_bundle(bundle, tmp_path / "bundle-native-pi.tar")
    packed = Packed(
        bundle,
        packed_tar.path,
        packed_tar.total,
        packed_tar.sha256,
        manifest_digest(bundle),
    )

    checked: list[tuple[bool, str, str]] = []

    def check_resumable(spec, session_ref: str) -> None:
        landed_file = home / "agents" / AGENT / pi_rel
        first = json.loads(landed_file.read_bytes().splitlines()[0])
        checked.append((spec.headless, spec.status, first["cwd"]))
        real_check(app, spec, session_ref)

    def runtime_context(actor: str, harness: str, _cwd: str, _profile, **_kwargs):
        root = AgentRuntimeContext.session_root_for(home / "agents" / actor, harness)
        return SimpleNamespace(harness=harness, roots=SimpleNamespace(session_root=root))

    app._agent_session_domains = SimpleNamespace(
        agent=SimpleNamespace(prepare_runtime_context=runtime_context)
    )
    app._report_legacy_agent_home = None
    app._report_agent_runtime_notices = lambda _context: None
    real_check = DaemonApplication._require_resumable_session
    app._require_resumable_session = check_resumable

    service.prepare(prepare_request("op-pi", harness="pi", landing_mode="dormant"))
    feed(service, "op-pi", packed)
    reply = service.receive(
        receive_request("op-pi", packed, harness="pi", args=(), landing_mode="dormant")
    )
    assert reply.session_ref == SESSION
    expected_cwd = str(home / "agents" / AGENT / "workspace")
    assert checked == [(False, "running", expected_cwd)]
    (row,) = app.desired_state.load().harnesses
    assert row.headless is False
    assert row.status == "running"


def test_target_refuses_mismatched_receive_landing_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_env
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    app, service, _home = target_env
    packed, _ = _logical_packed(tmp_path, "claude", SESSION)
    service.prepare(prepare_request("op-mismatch", landing_mode="dormant"))
    feed(service, "op-mismatch", packed)
    code = error_code(
        service.receive,
        receive_request("op-mismatch", packed, args=(), landing_mode="stopped"),
    )
    assert code == "TELEPORT_BAD_FRAME"
    assert not app.agents.exists(AGENT)
    assert app.desired_state.load().harnesses == ()


def test_target_refuses_agy_on_prepare_and_landing_state(
    monkeypatch: pytest.MonkeyPatch, target_env
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    app, service, home = target_env
    assert (
        error_code(
            service.prepare,
            prepare_request("op-agy", harness="agy", landing_mode="dormant"),
        )
        == "TELEPORT_RUNTIME_UNSUPPORTED"
    )
    workspace = home / "agents" / "agy-worker" / "workspace"
    workspace.mkdir(parents=True)
    created = app.agents.create("agy-worker", cwd=str(workspace))
    landed = target().Landed(
        name="agy-worker",
        uri=created.uri,
        entity_token=created.entity_token,
        home=workspace.parent,
        cwd=workspace,
        harness="agy",
    )
    req = ReceiveRequest(
        operation_id="op-agy-land",
        manifest_digest="ab" * 32,
        stream_sha256="cd" * 32,
        harness="agy",
        session_ref=None,
        routines=(),
        landing_mode="dormant",
    )
    with pytest.raises(ValueError, match="Unsupported landed harness"):
        LandingState(app).prepare(landed, req, None)
