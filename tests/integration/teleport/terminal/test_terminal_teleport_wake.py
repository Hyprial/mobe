# Decision record (file header; no inline comments by repository rule):
# - Exercises the full source -> wire -> target teleport pipeline for a
#   terminal agent behind TERMINAL_AGENT_TELEPORT_ENABLED=True:
#   AppSourceHost + AgentTeleportService + TeleportLink over real wire frames
#   to TeleportTargetService.handle_query + RegistryTargetHost + LandingState.
# - Proves the source terminal is stopped cleanly and waited until its program
#   ends, the logical model binding and transcript travel to the target, the
#   source agent and home are removed, and the target row lands in the dormant
#   state named by the hc-only design (headless=False, status="running", no
#   live hc terminal started during receive).
# - Includes the required expected-failure end-to-end wake test: delivering new
#   mail to the target inbox after dormant landing does not yet wake an hc
#   terminal on the moved session because step 3 mail-wake does not exist yet.
"""End-to-end terminal-agent teleport and dormant mail-wake verification."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import mobe.core.engine.teleport as teleport_pkg
from mobe.core.app.application.model_binding.admission import (
    saved_session_model,
    select,
)
from mobe.core.app.application.model_binding.configure.service import gateway_binding
from mobe.core.app.application.model_binding.teleport import LandingState
from mobe.core.app.composition.cells.agents import AgentCellRegistrar
from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.domain.cells.kinds.agent.registry._core import AgentRegistry
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    DeliveryLifecycle,
    InboxMessage,
    MemoryDeliveryTransport,
)
from mobe.core.edge.adapters.storage.bundle_stream.interface import unpack_stream
from mobe.core.edge.adapters.transport.transport import TransportSample
from mobe.core.engine.teleport.source import (
    AgentTeleportService,
    TeleportLink,
)
from mobe.core.engine.teleport.staging import StagingReceiver, staging_root
from mobe.core.engine.teleport.target import TeleportTargetService
from mobe.core.engine.teleport.wiring import source_ops
from mobe.core.engine.teleport.wiring.source import AppSourceHost, AppSourceRoutines
from mobe.core.engine.teleport.wiring.target import RegistryTargetHost
from mobe.core.engine.transfer.archive.session_files import (
    claude_session_target_in_session_root,
)
from mobe.core.runtime.agent.desired_state.store import DesiredStateStore
from mobe.core.runtime.ports import ModelProviderError
from mobe.core.runtime.ports.interface import (
    MemberTerminalKey,
    ObservedTerminal,
    TerminalEvidence,
    binding_directory,
)
from mobe.kernel import HarnessLaunchSpec, write_private_file_atomic
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime
from tests.daemon.teleport.support import QueryCall, ScriptedSession
from tests.support.actor_hosts import new_actor_host

SOURCE_NODE = "node-src"
TARGET_NODE = "node-tgt"
OWNER = "owner-1"
AGENT = "term-worker"
SESSION = "550e8400-e29b-41d4-a716-446655440000"
TRANSCRIPT_BODY = b'{"type":"user","message":"hello before teleport"}\n'


class _Events:
    def publish(self, event: object) -> None:
        pass


class _SeedableGateway:
    def __init__(self, *, online: bool) -> None:
        self.online = online

    def list_models(self) -> tuple[str, ...]:
        if not self.online:
            raise ModelProviderError("gateway_offline")
        return ("group/work",)

    def prepare_model(self, model_id: str):
        raise ModelProviderError("gateway_offline")


@dataclass
class _TerminalHostStub:
    rows: list[ObservedTerminal] = field(default_factory=list)
    stopped_refs: list[str] = field(default_factory=list)
    launched_sessions: list[str] = field(default_factory=list)
    running: bool = True

    def member_roles_snapshot(
        self, keys: tuple[MemberTerminalKey, ...]
    ) -> tuple[ObservedTerminal, ...] | None:
        wanted = set(keys)
        return tuple(row for row in self.rows if row.key in wanted)

    def stop_member_terminal(
        self, observed: ObservedTerminal, *, ended_only: bool = False
    ) -> None:
        self.stopped_refs.append(observed.ref)
        self.rows = [row for row in self.rows if row.ref != observed.ref]


def _make_node(tmp_path: Path, label: str, node_id: str, *, gateway_online: bool):
    mobe_home = tmp_path / label / "home"
    state_dir = tmp_path / label / "state"
    mobe_home.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    registry = AgentRegistry(
        state_dir / "agents.sqlite3",
        owner=OWNER,
        machine=node_id,
        mobe_home=mobe_home,
    )
    cells, _ = runtime(tmp_path / label / "cells", org_fs(f"user:{OWNER}")[0])
    registrar = AgentCellRegistrar(cells, registry, None)
    store = DesiredStateStore(state_dir / "desired.json")
    supervisor = _TerminalHostStub()

    app = SimpleNamespace(
        node_id=node_id,
        owner=OWNER,
        mobe_home=mobe_home,
        state_dir=state_dir,
        agents=registry,
        _agent_registry=registry,
        desired_state=store,
        _agent_cell_registrar=registrar,
        _cell_runtime=cells,
        _routine_service=None,
        _harnesses=SimpleNamespace(reconcile_session_refs=lambda: {}),
        _member_terminal_supervisor=supervisor,
        model_provider=_SeedableGateway(online=gateway_online),
    )

    def lifecycle_spec(spec: HarnessLaunchSpec) -> HarnessLaunchSpec:
        return spec

    def run_lifecycle(operation: Any, **_kwargs: Any) -> None:
        spec: HarnessLaunchSpec = operation.target
        if operation.kind is LifecycleKind.DEACTIVATE:
            store.remove_harness(spec.harness, spec.name, spec.member)
        elif operation.kind is LifecycleKind.REMOVE:
            store.remove_harness(spec.harness, spec.name, spec.member)
            registry.destroy(spec.name)
            shutil.rmtree(mobe_home / "agents" / spec.name, ignore_errors=True)
        elif operation.kind is LifecycleKind.CREATE:
            store.upsert_harness(spec)

    app._lifecycle_spec = lifecycle_spec
    app._run_lifecycle_operation = run_lifecycle
    app._teleport_source_binding = lambda spec: select(app, spec)
    app._require_resumable_session = lambda spec, ref: None
    return app, registry, cells, registrar, store, supervisor


def _seed_running_terminal_agent(source_app: Any) -> Path:
    home = Path(source_app.mobe_home) / "agents" / AGENT
    workspace = home / "workspace"
    created = source_app.agents.create(AGENT, cwd=str(workspace))
    source_app.agents.ensure_home(
        AGENT, expected_entity_token=created.entity_token
    )
    write_private_file_atomic(workspace / "notes.txt", b"terminal workspace\n")
    source_app._agent_cell_registrar.settle(AGENT)

    runtime_coord, _ = gateway_binding(
        source_app,
        {"name": AGENT, "member": created.uri},
        supports=lambda h, mode: h == "claude" and mode == "interactive",
    )
    cell_rev = runtime_coord.cell.read()[0].revision
    runtime_coord.configure_selection(
        "op-seed-model",
        0,
        cell_rev,
        {"model": "group/work", "harness": "claude", "mode": "interactive"},
    )
    committed = runtime_coord.active_status().binding
    assert committed is not None
    spec = HarnessLaunchSpec(
        "claude",
        AGENT,
        False,
        cwd=str(workspace),
        session_ref=SESSION,
        status="running",
        model="group/work",
        model_binding={
            "bindingRef": committed.binding_ref,
            "bindingRevision": committed.binding_revision,
        },
    )
    source_app.desired_state.upsert_harness(spec)
    root = binding_directory(spec, home)
    transcript = claude_session_target_in_session_root(
        root / "claude/projects", str(workspace), SESSION
    )
    write_private_file_atomic(transcript, TRANSCRIPT_BODY)

    source_app._member_terminal_supervisor.rows.append(
        ObservedTerminal(
            key=MemberTerminalKey(created.agent_id, AGENT, "tui"),
            ref="t-live",
            evidence=TerminalEvidence.LIVE,
            spec_digest="digest-src",
            core_id="core-src",
            launch_id="a" * 32,
            process_pid=8123,
        )
    )
    return home


def _run_terminal_teleport(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_POLL_SECONDS", 0.001, raising=False)
    polls = {"alive": 2}

    def fake_probe(pid: int) -> None:
        if pid == 8123 and polls["alive"] > 0:
            polls["alive"] -= 1
            return
        raise ProcessLookupError(pid)

    monkeypatch.setattr(source_ops, "process_birth_identity", lambda _pid: "birth-8123", raising=False)
    monkeypatch.setattr(source_ops, "probe_process", fake_probe, raising=False)

    src_app, src_reg, src_cells, src_registrar, _src_store, src_sup = _make_node(
        tmp_path, "src", SOURCE_NODE, gateway_online=True
    )
    tgt_app, tgt_reg, tgt_cells, tgt_registrar, tgt_store, tgt_sup = _make_node(
        tmp_path, "tgt", TARGET_NODE, gateway_online=False
    )
    inbox_db = Path(tgt_app.state_dir) / "inbox.sqlite3"
    tgt_inbox = DeliveryCustodyFacade(
        DeliveryCustodyCoordinator(
            inbox_db,
            MemoryDeliveryTransport(),
            _Events(),
            actor_host=new_actor_host(),
        ),
        inbox_db,
    )
    target_host = RegistryTargetHost(
        node_id=TARGET_NODE,
        owner=OWNER,
        registry=tgt_reg,
        mobe_home=tgt_app.mobe_home,
        state_dir=tgt_app.state_dir,
        runtime_available=lambda h: h == "claude",
        landing_state=LandingState(tgt_app),
    )
    target_service = TeleportTargetService(
        host=target_host,
        receiver=StagingReceiver(staging_root(tgt_app.mobe_home, tgt_app.state_dir)),
        unpack_stream=unpack_stream,
    )

    def cleanup() -> None:
        target_service.close()
        tgt_inbox.close()
        src_registrar.detach()
        tgt_registrar.detach()
        src_cells.close()
        tgt_cells.close()
        src_reg.close()
        tgt_reg.close()

    try:
        src_home = _seed_running_terminal_agent(src_app)

        def wire_responder(call: QueryCall) -> list[TransportSample]:
            replies = target_service.handle_query(call.key, call.payload)
            return [TransportSample(key=k, payload=body) for k, body in replies]

        workdir_root = Path(src_app.state_dir) / "teleport-work"
        workdir_root.mkdir()
        source_service = AgentTeleportService(
            AppSourceHost(src_app),
            AppSourceRoutines(src_app),
            TeleportLink(ScriptedSession(wire_responder)),
            workdir_root=workdir_root,
            new_operation_id=lambda: "op-e2e-term",
        )
        result = source_service.run(AGENT, to=TARGET_NODE)
        return (
            result,
            polls["alive"],
            src_home,
            src_app,
            src_sup,
            tgt_app,
            tgt_store,
            tgt_sup,
            tgt_inbox,
            cleanup,
        )
    except BaseException:
        cleanup()
        raise


def test_terminal_agent_teleports_and_lands_dormant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (
        result,
        remaining_polls,
        src_home,
        src_app,
        src_sup,
        tgt_app,
        tgt_store,
        tgt_sup,
        _tgt_inbox,
        cleanup,
    ) = _run_terminal_teleport(tmp_path, monkeypatch)
    try:
        assert result["ok"] is True
        assert src_sup.stopped_refs == ["t-live"]
        assert remaining_polls == 0
        assert src_app.agents.get(AGENT) is None
        assert not src_home.exists()

        (landed_row,) = tgt_store.load().harnesses
        assert landed_row.headless is False
        assert landed_row.status == "running"
        assert landed_row.session_ref == SESSION
        assert tgt_sup.launched_sessions == []

        binding = select(tgt_app, landed_row)
        assert binding is not None
        assert binding.configuration.mode == "interactive"
        assert saved_session_model(tgt_store.load().harnesses, landed_row) == "group/work"

        landed_home = Path(tgt_app.mobe_home) / "agents" / AGENT
        assert (landed_home / "workspace" / "notes.txt").read_bytes() == b"terminal workspace\n"
        landed_root = binding_directory(landed_row, landed_home)
        installed = claude_session_target_in_session_root(
            landed_root / "claude/projects", landed_row.cwd, SESSION
        )
        assert installed.read_bytes() == TRANSCRIPT_BODY
    finally:
        cleanup()


@pytest.mark.xfail(
    raises=AssertionError,
    strict=True,
    reason="Step 3 mail-wake for dormant terminal agents does not exist yet",
)
def test_mail_to_landed_dormant_terminal_agent_wakes_moved_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Expected failure: step 3 waking on mail for dormant terminal agents is not implemented yet.

    Teleport lands the terminal agent row on the target in the dormant state
    the hc-only design names (``headless=False``, ``status="running"``, no live
    ``hc`` terminal).  Once step 3 wires unsettled inbox mail to launch a
    dormant member's ``hc`` terminal with its saved ``session_ref`` and deliver
    the mail bell, arriving mail here will start the terminal on ``SESSION``.
    """

    (
        result,
        _remaining_polls,
        _src_home,
        _src_app,
        _src_sup,
        _tgt_app,
        tgt_store,
        tgt_sup,
        tgt_inbox,
        cleanup,
    ) = _run_terminal_teleport(tmp_path, monkeypatch)
    try:
        landed_uri = result["to"]["uri"]
        (landed_row,) = tgt_store.load().harnesses
        assert landed_row.headless is False
        assert landed_row.status == "running"
        assert landed_row.session_ref == SESSION

        mail = InboxMessage(
            message_id="msg-wake-1",
            conversation_id="conv-wake-1",
            sender="agent://owner-1/node-src/sender",
            recipient=landed_uri,
            payload=json.dumps(
                {"message": "wake after teleport", "origin": {"kind": "agent"}}
            ).encode(),
            intent="request",
            lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            created_at_ms=1_000,
        )
        assert tgt_inbox.receive(mail).accepted
        assert tgt_sup.launched_sessions == [SESSION]
    finally:
        cleanup()
