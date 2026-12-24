# Decision record (file header; no inline comments by repository rule):
# - Verifies source_ops.resolve_source_target, desired_spec, quiesce and
#   restart for terminal agents when TERMINAL_AGENT_TELEPORT_ENABLED is on.
# - Proves quiesce stops every member terminal role cleanly (including Codex
#   tui + app-server pairs) and waits until both the terminal observation is
#   gone and every observed live program process has ended by PID and birth
#   identity before returning True.
# - Proves fail-closed refusal when hc core is unreachable before the stop
#   (for both running and stopped rows, since stored stopped status does not
#   prove OS program exit), when hc core dies during the wait while a program
#   remains alive, when probe_process raises an unexpected OSError, or when a
#   birth identity is missing across PID reuse; and proves quiesce succeeds
#   when hc core dies after observing the member's terminals and every observed
#   program ends by PID and birth identity.
# - Proves a refused teleport of an already-stopped terminal row restores the
#   stopped desired-state row via DesiredStateStore.upsert_harness without
#   launching a live terminal, leaving the source resumable and usable again.
"""Terminal-agent source resolution, fail-closed quiesce, and restore tests."""

from __future__ import annotations

import errno
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import mobe.core.engine.teleport as teleport_pkg
from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.edge.adapters.transport.transport import TransportSample
from mobe.core.engine.teleport import (
    TeleportError,
    decode_frame,
    encode_error_reply,
    encode_frame,
)
from mobe.core.engine.teleport.source import (
    AgentTeleportService,
    TeleportLink,
    TeleportRunError,
)
from mobe.core.engine.teleport.wiring import source as source_wiring
from mobe.core.engine.teleport.wiring import source_ops
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.core.runtime.agent.desired_state.store import DesiredStateStore
from mobe.core.runtime.harness.runtime.ports import (
    EnsureHarnessCommand,
    HarnessLaunchProjection,
)
from mobe.core.runtime.ports.interface import (
    MemberTerminalKey,
    ObservedTerminal,
    TerminalEvidence,
)
from mobe.kernel import (
    DaemonRequestError,
    HarnessLaunchSpec,
    LifecycleMutationRequest,
    ipc_errors,
    write_private_file_atomic,
)

from ..support import QueryCall, ScriptedSession

AGENT_ID = "a." + "b" * 26


@dataclass
class _FakeSupervisor:
    rows: list[ObservedTerminal] = field(default_factory=list)
    stopped: list[tuple[str, bool]] = field(default_factory=list)
    running: bool = True
    retain_after_stop: int = 0
    die_on_stop: bool = False

    def member_roles_snapshot(
        self, keys: tuple[MemberTerminalKey, ...]
    ) -> tuple[ObservedTerminal, ...] | None:
        if not self.running:
            return None
        wanted = set(keys)
        matched = tuple(row for row in self.rows if row.key in wanted)
        return matched

    def stop_member_terminal(
        self, observed: ObservedTerminal, *, ended_only: bool = False
    ) -> None:
        if not self.running:
            raise OSError("hc core socket is unreachable")
        self.stopped.append((observed.ref, ended_only))
        if self.die_on_stop:
            self.running = False
            raise OSError("hc core died during terminal stop")
        if self.retain_after_stop > 0:
            self.retain_after_stop -= 1
            return
        self.rows = [row for row in self.rows if row.ref != observed.ref]


def _observed(
    member: str,
    role: str,
    ref: str,
    *,
    pid: int = 4242,
    evidence: TerminalEvidence = TerminalEvidence.LIVE,
) -> ObservedTerminal:
    return ObservedTerminal(
        key=MemberTerminalKey(AGENT_ID, member, role),
        ref=ref,
        evidence=evidence,
        spec_digest="digest-1",
        core_id="core-1",
        launch_id="1" * 32,
        process_pid=pid,
    )


def _app(
    specs: tuple[HarnessLaunchSpec, ...],
    supervisor: Any = None,
) -> Any:
    agent = SimpleNamespace(actor="w1", agent_id=AGENT_ID, uri="agent://owner-1/node-a/w1")
    calls: list[Any] = []
    return SimpleNamespace(
        agents=SimpleNamespace(get=lambda name: agent if name == "w1" else None),
        desired_state=SimpleNamespace(load=lambda: DesiredState(harnesses=specs)),
        _harnesses=SimpleNamespace(reconcile_session_refs=lambda: {}),
        _lifecycle_spec=lambda spec: ("lifecycle", spec.harness, spec.name, spec.headless),
        _run_lifecycle_operation=lambda op, **kw: calls.append(op),
        _member_terminal_supervisor=supervisor,
        calls=calls,
    )


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_switch_on_resolves_terminal_target_and_desired_spec(
    monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    spec = HarnessLaunchSpec(harness, "w1", False, session_ref="sess-1")
    state = DesiredState(harnesses=(spec,))
    target = source_ops.resolve_source_target(state, name="w1")
    assert target.entrypoint == source_ops.ENTRYPOINT_TERMINAL
    assert target.spec == spec
    assert source_ops.desired_spec(_app((spec,)), "w1", harness) == spec


def test_switch_on_still_refuses_agy_in_desired_spec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    spec = HarnessLaunchSpec("agy", "w1", False, session_ref="sess-1")
    with pytest.raises(DaemonRequestError) as caught:
        source_ops.desired_spec(_app((spec,)), "w1", "agy")
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT


def test_quiesce_stops_terminal_cleanly_and_waits_until_program_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_POLL_SECONDS", 0.001, raising=False)
    supervisor = _FakeSupervisor(rows=[_observed("w1", "tui", "t1", pid=9101)])
    spec = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1")
    app = _app((spec,), supervisor=supervisor)

    remaining_alive_polls = {"count": 3}

    def fake_birth(pid: int) -> str | None:
        return "birth-9101" if pid == 9101 else None

    def fake_probe(pid: int) -> None:
        assert pid == 9101
        if remaining_alive_polls["count"] > 0:
            remaining_alive_polls["count"] -= 1
            return
        raise ProcessLookupError(pid)

    monkeypatch.setattr(source_ops, "process_birth_identity", fake_birth, raising=False)
    monkeypatch.setattr(source_ops, "probe_process", fake_probe, raising=False)

    spec_json, quiescent = source_ops.quiesce(app, "w1", "claude", "op-q1")
    assert quiescent is True
    assert HarnessLaunchSpec.from_json(spec_json, "spec") == spec
    assert len(app.calls) == 1 and app.calls[0].kind is LifecycleKind.DEACTIVATE
    assert supervisor.stopped == [("t1", False)]
    assert supervisor.rows == []
    assert remaining_alive_polls["count"] == 0


def test_quiesce_stops_both_codex_terminals_tui_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_POLL_SECONDS", 0.001, raising=False)
    supervisor = _FakeSupervisor(
        rows=[
            _observed("w1", "tui", "t-tui", pid=9201),
            _observed("w1", "app-server", "t-srv", pid=9202, evidence=TerminalEvidence.PROGRAM_ENDED),
        ]
    )
    spec = HarnessLaunchSpec("codex", "w1", False, session_ref="thread-1")
    app = _app((spec,), supervisor=supervisor)

    monkeypatch.setattr(source_ops, "process_birth_identity", lambda pid: f"b-{pid}", raising=False)

    def dead_probe(pid: int) -> None:
        raise ProcessLookupError(pid)

    monkeypatch.setattr(source_ops, "probe_process", dead_probe, raising=False)

    _, quiescent = source_ops.quiesce(app, "w1", "codex", "op-q2")
    assert quiescent is True
    assert supervisor.stopped == [("t-tui", False), ("t-srv", True)]
    assert supervisor.rows == []


def test_quiesce_returns_false_when_program_never_ends_within_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_SECONDS", 0.02, raising=False)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_POLL_SECONDS", 0.005, raising=False)
    supervisor = _FakeSupervisor(rows=[_observed("w1", "tui", "t1", pid=9301)])
    spec = HarnessLaunchSpec("pi", "w1", False, session_ref="sess-pi")
    app = _app((spec,), supervisor=supervisor)

    monkeypatch.setattr(source_ops, "process_birth_identity", lambda _pid: "birth-9301", raising=False)
    monkeypatch.setattr(source_ops, "probe_process", lambda _pid: None, raising=False)
    monkeypatch.setattr(
        source_ops, "process_exited_unreaped", lambda _pid, _birth: False, raising=False
    )

    _, quiescent = source_ops.quiesce(app, "w1", "pi", "op-q3")
    assert quiescent is False


def test_quiesce_refuses_when_core_dead_before_stop_with_running_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_SECONDS", 0.02, raising=False)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_POLL_SECONDS", 0.005, raising=False)

    def dead_probe(pid: int) -> None:
        raise ProcessLookupError(pid)

    monkeypatch.setattr(source_ops, "probe_process", dead_probe, raising=False)

    dead_supervisor = _FakeSupervisor(
        rows=[_observed("w1", "tui", "t1", pid=9351)],
        running=False,
    )
    running_spec = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1", status="running")
    direct_app = _app((running_spec,), supervisor=dead_supervisor)
    _, quiescent_direct = source_ops.quiesce(direct_app, "w1", "claude", "op-dead-direct")
    assert quiescent_direct is False

    connector_app = _app((running_spec,), supervisor=None)
    connector_app.mobe_home = tmp_path / "missing-hc-home"
    connector_app._member_terminal_connector = SimpleNamespace(
        supervisor_for=lambda _app: dead_supervisor
    )
    _, quiescent_connector = source_ops.quiesce(
        connector_app, "w1", "claude", "op-dead-connector"
    )
    assert quiescent_connector is False

    stopped_spec = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1", status="stopped")
    stopped_app = _app((stopped_spec,), supervisor=dead_supervisor)
    _, quiescent_stopped = source_ops.quiesce(stopped_app, "w1", "claude", "op-dead-stopped")
    assert quiescent_stopped is False


def test_quiesce_refuses_when_core_dies_during_wait_with_program_alive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_SECONDS", 0.02, raising=False)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_POLL_SECONDS", 0.005, raising=False)
    supervisor = _FakeSupervisor(
        rows=[_observed("w1", "tui", "t1", pid=9401)],
        die_on_stop=True,
    )
    spec = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1", status="running")
    app = _app((spec,), supervisor=supervisor)

    monkeypatch.setattr(
        source_ops,
        "process_birth_identity",
        lambda pid: "birth-9401" if pid == 9401 else None,
        raising=False,
    )
    monkeypatch.setattr(source_ops, "probe_process", lambda _pid: None, raising=False)
    monkeypatch.setattr(
        source_ops, "process_exited_unreaped", lambda _pid, _birth: False, raising=False
    )

    _, quiescent = source_ops.quiesce(app, "w1", "claude", "op-core-dies-alive")
    assert quiescent is False
    assert supervisor.running is False


def test_quiesce_succeeds_when_core_dies_during_wait_and_program_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_SECONDS", 0.2, raising=False)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_POLL_SECONDS", 0.001, raising=False)
    supervisor = _FakeSupervisor(
        rows=[_observed("w1", "tui", "t1", pid=9501)],
        die_on_stop=True,
    )
    spec = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1", status="running")
    app = _app((spec,), supervisor=supervisor)

    remaining_alive_polls = {"count": 2}

    def fake_probe(pid: int) -> None:
        assert pid == 9501
        if remaining_alive_polls["count"] > 0:
            remaining_alive_polls["count"] -= 1
            return
        raise ProcessLookupError(pid)

    monkeypatch.setattr(
        source_ops,
        "process_birth_identity",
        lambda pid: "birth-9501" if pid == 9501 else None,
        raising=False,
    )
    monkeypatch.setattr(source_ops, "probe_process", fake_probe, raising=False)
    monkeypatch.setattr(
        source_ops, "process_exited_unreaped", lambda _pid, _birth: False, raising=False
    )

    _, quiescent = source_ops.quiesce(app, "w1", "claude", "op-core-dies-ended")
    assert quiescent is True
    assert supervisor.running is False
    assert remaining_alive_polls["count"] == 0


def test_quiesce_refuses_on_unexpected_oserror_from_process_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_SECONDS", 0.02, raising=False)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_POLL_SECONDS", 0.005, raising=False)
    supervisor = _FakeSupervisor(rows=[_observed("w1", "tui", "t1", pid=9601)])
    spec = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1", status="running")
    app = _app((spec,), supervisor=supervisor)

    def permission_probe(_pid: int) -> None:
        raise PermissionError(errno.EPERM, "operation not permitted")

    monkeypatch.setattr(
        source_ops, "process_birth_identity", lambda _pid: "birth-9601", raising=False
    )
    monkeypatch.setattr(source_ops, "probe_process", permission_probe, raising=False)

    assert source_ops._program_ended(9601, "birth-9601") is False
    _, quiescent = source_ops.quiesce(app, "w1", "claude", "op-oserror")
    assert quiescent is False

    def io_error_probe(_pid: int) -> None:
        raise OSError(errno.EIO, "probe io failure")

    monkeypatch.setattr(source_ops, "probe_process", io_error_probe, raising=False)
    assert source_ops._program_ended(9601, "birth-9601") is False


def test_quiesce_refuses_on_missing_birth_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_SECONDS", 0.02, raising=False)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_POLL_SECONDS", 0.005, raising=False)

    births_initial_missing = iter([None, "birth-reused", "birth-reused", "birth-reused"])
    monkeypatch.setattr(
        source_ops,
        "process_birth_identity",
        lambda _pid: next(births_initial_missing, "birth-reused"),
        raising=False,
    )
    monkeypatch.setattr(source_ops, "probe_process", lambda _pid: None, raising=False)
    monkeypatch.setattr(
        source_ops, "process_exited_unreaped", lambda _pid, _birth: False, raising=False
    )

    sup_initial = _FakeSupervisor(rows=[_observed("w1", "tui", "t1", pid=9701)])
    spec = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1", status="running")
    _, quiescent_initial_missing = source_ops.quiesce(
        _app((spec,), supervisor=sup_initial), "w1", "claude", "op-missing-birth-1"
    )
    assert quiescent_initial_missing is False
    assert source_ops._program_ended(9701, None) is False

    recorded = {"initial": True}

    def birth_then_unknown(_pid: int) -> str | None:
        if recorded["initial"]:
            recorded["initial"] = False
            return "birth-9702"
        return None

    monkeypatch.setattr(
        source_ops, "process_birth_identity", birth_then_unknown, raising=False
    )
    sup_reused = _FakeSupervisor(rows=[_observed("w1", "tui", "t2", pid=9702)])
    _, quiescent_reused_unknown = source_ops.quiesce(
        _app((spec,), supervisor=sup_reused), "w1", "claude", "op-missing-birth-2"
    )
    assert quiescent_reused_unknown is False
    assert source_ops._program_ended(9702, "birth-9702") is False


def test_refused_teleport_restores_already_stopped_terminal_source_usably(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_SECONDS", 0.02, raising=False)
    monkeypatch.setattr(source_ops, "TERMINAL_QUIESCE_POLL_SECONDS", 0.005, raising=False)

    mobe_home = tmp_path / "home"
    home = mobe_home / "agents" / "w1"
    workspace = home / "workspace"
    (home / "state" / "sessions" / "claude" / "proj").mkdir(parents=True)
    workspace.mkdir(parents=True)
    write_private_file_atomic(
        home / "state" / "sessions" / "claude" / "proj" / "sess-stopped-1.jsonl",
        b'{"type":"user","message":"saved stopped session"}\n',
    )

    store = DesiredStateStore(tmp_path / "desired.json")
    stopped_spec = HarnessLaunchSpec(
        "claude",
        "w1",
        False,
        args=("--verbose",),
        cwd=str(workspace),
        session_ref="sess-stopped-1",
        status="stopped",
    )
    store.upsert_harness(stopped_spec)

    supervisor = _FakeSupervisor(rows=[], running=False)
    agent_record = SimpleNamespace(
        actor="w1",
        agent_id=AGENT_ID,
        uri="agent://owner-1/node-a/w1",
        adapter_bindings=(),
        entity_token="tok-1",
        to_json=lambda: {},
    )
    lifecycle_kinds: list[LifecycleKind] = []

    def run_lifecycle(operation: Any, **_kwargs: Any) -> None:
        lifecycle_kinds.append(operation.kind)
        target: HarnessLaunchSpec = operation.target
        if operation.kind is LifecycleKind.DEACTIVATE:
            store.remove_harness(target.harness, target.name, target.member)
            return
        if operation.kind is LifecycleKind.CREATE:
            raise AssertionError(
                "restart must not launch a live harness for an already-stopped terminal"
            )
        raise AssertionError(f"unexpected lifecycle operation {operation.kind}")

    app = SimpleNamespace(
        node_id="node-a",
        owner="owner-1",
        mobe_home=mobe_home,
        state_dir=tmp_path / "state",
        agents=SimpleNamespace(
            get=lambda name: agent_record if name == "w1" else None,
            require=lambda name: agent_record,
        ),
        _agent_registry=SimpleNamespace(
            home_receipt=lambda _actor: SimpleNamespace(path=str(home)),
            secret_inventory=lambda *a, **k: (),
        ),
        desired_state=store,
        _harnesses=SimpleNamespace(reconcile_session_refs=lambda: {}),
        _routine_service=None,
        _member_terminal_supervisor=supervisor,
        _lifecycle_spec=lambda spec: spec,
        _run_lifecycle_operation=run_lifecycle,
        _teleport_source_binding=lambda _spec: None,
        _require_resumable_session=lambda _spec, _ref: None,
    )

    def peer_responder(call: QueryCall) -> list[TransportSample]:
        header = decode_frame(call.payload).header
        op = header["op"]
        op_id = header["operationId"]
        if op == "prepare":
            reply = encode_frame(
                {
                    "v": 1,
                    "op": "prepare",
                    "operationId": op_id,
                    "ok": True,
                    "targetNode": "node-b",
                    "dryRun": False,
                    "landingMode": "dormant",
                }
            )
            return [TransportSample(key=call.key, payload=reply)]
        if op == "chunk":
            persisted = header["offset"] + header["size"]
            reply = encode_frame(
                {"v": 1, "op": "chunk", "operationId": op_id, "ok": True, "persisted": persisted}
            )
            return [TransportSample(key=call.key, payload=reply)]
        if op == "receive":
            body = encode_error_reply(
                "receive",
                op_id,
                TeleportError("TELEPORT_TARGET_REJECTED", "target refused landing"),
            )
            return [TransportSample(key=call.key, payload=body)]
        reply = encode_frame({"v": 1, "op": "abort", "operationId": op_id, "ok": True})
        return [TransportSample(key=call.key, payload=reply)]

    workdir_root = tmp_path / "teleport-work"
    workdir_root.mkdir()
    counter = {"n": 0}

    def next_op_id() -> str:
        counter["n"] += 1
        return f"op-stopped-restore-{counter['n']}"

    service = AgentTeleportService(
        source_wiring.AppSourceHost(app),
        source_wiring.AppSourceRoutines(app),
        TeleportLink(ScriptedSession(peer_responder)),
        workdir_root=workdir_root,
        new_operation_id=next_op_id,
    )

    with pytest.raises(TeleportRunError) as refused_quiesce:
        service.run("w1", to="node-b")
    assert refused_quiesce.value.code == "TELEPORT_SOURCE_NOT_QUIESCED"
    assert lifecycle_kinds == [LifecycleKind.DEACTIVATE]
    assert store.load().harnesses == (stopped_spec,)
    resource_after_quiesce = next(
        item
        for item in store.load().lifecycle_resources
        if item.domain == "harness" and item.resource_key == "harness:claude:w1"
    )
    assert resource_after_quiesce.active is True

    supervisor.running = True
    with pytest.raises(TeleportRunError) as refused_receive:
        service.run("w1", to="node-b")
    assert refused_receive.value.code == "TELEPORT_TARGET_REJECTED"
    assert lifecycle_kinds == [LifecycleKind.DEACTIVATE, LifecycleKind.DEACTIVATE]
    assert store.load().harnesses == (stopped_spec,)

    described = source_wiring.AppSourceHost(app).describe("w1")
    assert described.headless is False
    assert described.session_ref == "sess-stopped-1"
    assert source_ops.desired_spec(app, "w1", "claude") == stopped_spec

    restored_resource = next(
        item
        for item in store.load().lifecycle_resources
        if item.domain == "harness" and item.resource_key == "harness:claude:w1"
    )
    assert restored_resource.active is True
    ensure_cmd = EnsureHarnessCommand(
        "corr-resume-1",
        HarnessLaunchProjection(
            harness="claude",
            name="w1",
            headless=False,
            args=stopped_spec.args,
            cwd=stopped_spec.cwd,
            session_ref=stopped_spec.session_ref,
        ),
        retained_stopped=stopped_spec,
    )
    provenance, _ = store.apply_harness_lifecycle(
        LifecycleMutationRequest(
            correlation_id="corr-resume-1",
            attempt_token="attempt-resume-1",
            operation_id="op-resume-1",
            expected_resource_token=None,
            payload=ensure_cmd,
        )
    )
    running_spec = HarnessLaunchSpec(
        "claude",
        "w1",
        False,
        args=stopped_spec.args,
        cwd=stopped_spec.cwd,
        session_ref=stopped_spec.session_ref,
        status="running",
    )
    assert (
        store.confirm_harness_lifecycle(
            "attempt-resume-1", provenance.resource_token, running_spec
        )
        is True
    )
    assert store.load().harnesses == (running_spec,)
