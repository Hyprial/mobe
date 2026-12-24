# Decision record (file header; no inline comments by repository rule):
# - Verifies source_ops.resolve_source_target, desired_spec and quiesce for
#   terminal agents when TERMINAL_AGENT_TELEPORT_ENABLED is on.
# - Proves quiesce stops every member terminal role cleanly (including Codex
#   tui + app-server pairs) and waits until both the terminal observation is
#   gone and the program process has ended before returning True; fails closed
#   with False when the program or terminal does not end within the budget.
"""Terminal-agent source resolution and clean terminal quiesce tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

import mobe.core.engine.teleport as teleport_pkg
from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.engine.teleport.wiring import source_ops
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.core.runtime.ports.interface import (
    MemberTerminalKey,
    ObservedTerminal,
    TerminalEvidence,
)
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors

AGENT_ID = "a." + "b" * 26


@dataclass
class _FakeSupervisor:
    rows: list[ObservedTerminal] = field(default_factory=list)
    stopped: list[tuple[str, bool]] = field(default_factory=list)
    running: bool = True
    retain_after_stop: int = 0

    def member_roles_snapshot(
        self, keys: tuple[MemberTerminalKey, ...]
    ) -> tuple[ObservedTerminal, ...] | None:
        wanted = set(keys)
        matched = tuple(row for row in self.rows if row.key in wanted)
        return matched

    def stop_member_terminal(
        self, observed: ObservedTerminal, *, ended_only: bool = False
    ) -> None:
        self.stopped.append((observed.ref, ended_only))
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
    monkeypatch.setattr(source_ops, "process_exited_unreaped", lambda _pid: False, raising=False)

    _, quiescent = source_ops.quiesce(app, "w1", "pi", "op-q3")
    assert quiescent is False
