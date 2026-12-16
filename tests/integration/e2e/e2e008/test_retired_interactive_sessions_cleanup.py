# Decision notes (retired S9 interactive session readers cleanup):
# - Behavioral regression tests for the four owned interactive E2E runners and
#   contract/e2e/_interactive_member.py: exact fresh launch + carrier
#   confirmation, release, unavailable carrier evidence failing closed
#   (BLOCKED), wrong actor/incarnation rejection, and daemon-managed sender.
"""Behavioral regression tests for retired S9 interactive session E2E readers."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.observability.model import RunFacts
from mobe.core.domain.cells.observability.policy import RunPolicy
from mobe.core.domain.cells.observability.reducer import derive_run_state

ROOT = Path(__file__).resolve().parents[4]
SCENARIOS = ROOT / "contract" / "e2e"


def _load(filename: str, name: str) -> Any:
    path = SCENARIOS / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    original_path = sys.path[:]
    sys.modules[spec.name] = module
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = original_path
        sys.modules.pop(spec.name, None)
    return module


def _state(*, known: bool, terminal_status: str | None = "idle", exit_verified: bool = False) -> dict[str, Any]:
    facts = RunFacts(
        source_epoch="ep:1",
        known=known,
        running=known and not exit_verified,
        exit_verified=exit_verified,
        process_exit_supported=exit_verified,
        terminal_observed=not exit_verified,
        terminal_status=terminal_status,
    )
    return derive_run_state(facts, RunPolicy(), now_ms=100, monotonic_ms=100)


def _ps(
    *,
    name: str = "worker",
    uri: str = "agent:e2e:node-1:a.11111111",
    harness: str | None = "claude",
    runtime: str | None = "interactive",
    status: str = "online",
    session_id: str | None = "sess-1",
    known: bool | None = True,
    connector_running: bool = True,
    terminal_status: str | None = "idle",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "actor": name,
        "uri": uri,
        "owner": "e2e",
        "machine": "node-1",
        "status": status,
        "harness": harness,
        "runtime": runtime,
        "sessionId": session_id,
    }
    if known is not None:
        row["runState"] = _state(
            known=known,
            terminal_status=terminal_status,
            exit_verified=status == "offline",
        )
    connectors = (
        [{"runtime": harness or "claude", "name": name, "running": connector_running, "pid": 42 if connector_running else None}]
        if harness or not connector_running
        else []
    )
    return {"daemon": {"nodeId": "node-1", "owner": "e2e"}, "interactiveSessions": [], "connectors": connectors, "agents": [row]}


def test_e2e008_start_tui_requires_fresh_launch_and_carrier_confirmation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unit-not-a-real-key")
    run008 = _load("run-cc-tui-worker.py", "e2e008_fresh")
    config_dir = tmp_path / "claude-ci"
    config_dir.mkdir()
    (tmp_path / "cc-debug.log").write_text(f"settings {config_dir}/settings.json\n", encoding="utf-8")
    snapshots = iter(
        [
            _ps(name="cc-tui-1", session_id="sess-old", known=True),
            _ps(name="cc-tui-1", session_id="sess-new", known=False),
            _ps(name="cc-tui-1", session_id="sess-new", known=True),
        ]
    )
    polls = 0

    def next_ps() -> dict[str, Any]:
        nonlocal polls
        polls += 1
        return next(snapshots)

    worker = SimpleNamespace(
        root=tmp_path,
        env={"MOBE_HOME": str(tmp_path / "h"), "HARNESS_STATE_DIR": str(tmp_path / "s")},
        ps=next_ps,
    )
    monkeypatch.setattr(run008, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setattr(run008, "tmux_alive", lambda _s: True)
    monkeypatch.setattr(run008, "approve_attended_prompts", lambda _s, _a, _c: "")
    monkeypatch.setattr(run008.time, "sleep", lambda _s: None)

    _session, registered = run008.start_tui(
        Path("/tmp/mobe"),
        worker,
        "agent:e2e:node-1:cc-tui-1",
        tmp_path / "cc-workspace" / "busy",
        config_dir,
        suffix="unit",
        attended=False,
        previous_session_ref="sess-old",
    )
    assert polls == 3
    assert registered["actor"] == "agent:e2e:node-1:a.11111111"
    assert registered["sessionRef"] == "sess-new"
    assert registered["carrierConfirmed"] is True


def test_e2e008_unavailable_observation_blocks_and_release_tracks_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unit-not-a-real-key")
    run008 = _load("run-cc-tui-worker.py", "e2e008_blocked_release")
    stopped: list[str] = []
    worker = SimpleNamespace(
        root=tmp_path,
        env={"MOBE_HOME": str(tmp_path / "h"), "HARNESS_STATE_DIR": str(tmp_path / "s")},
        ps=lambda: _ps(name="cc-tui-1", known=None),
    )
    monkeypatch.setattr(run008, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setattr(run008, "stop_tui", stopped.append)

    with pytest.raises(run008.Blocked, match="turnBoundaries"):
        run008.start_tui(
            Path("/tmp/mobe"),
            worker,
            "agent:e2e:node-1:cc-tui-1",
            tmp_path / "cc-workspace" / "busy",
            tmp_path / "claude-ci",
            suffix="unit",
            attended=False,
        )
    assert len(stopped) == 1

    online = SimpleNamespace(ps=lambda: _ps(name="cc-tui-1", status="online", known=True))
    offline = SimpleNamespace(
        ps=lambda: _ps(name="cc-tui-1", status="offline", harness=None, runtime=None, session_id=None, known=False, connector_running=False)
    )
    uri = "agent:e2e:node-1:a.11111111"
    assert run008.is_member_released(run008.interactive_member(online, uri)) is False
    assert run008.is_member_released(run008.interactive_member(offline, uri)) is True


def test_wrong_actor_incarnation_and_wrong_harness_are_rejected() -> None:
    run_pi = _load("run-pi-interactive-attach-manual.py", "pi_member_checks")
    wrong_harness = SimpleNamespace(ps=lambda: _ps(name="pi-tui-1", harness="claude", known=True))
    assert run_pi.require_confirmed_interactive_member(run_pi.interactive_member(wrong_harness, "pi-tui-1"), harness="pi") is None

    pi_online = SimpleNamespace(ps=lambda: _ps(name="pi-tui-1", uri="agent:e2e:node-1:a.new00002", harness="pi", known=True))
    assert run_pi.interactive_member(pi_online, "agent:e2e:node-1:a.old00001") is None
    confirmed = run_pi.require_confirmed_interactive_member(run_pi.interactive_member(pi_online, "pi-tui-1"), harness="pi")
    assert confirmed is not None and confirmed["actor"] == "agent:e2e:node-1:a.new00002"

    missing_evidence = SimpleNamespace(ps=lambda: _ps(name="pi-tui-1", harness="pi", known=None))
    with pytest.raises(run_pi.CarrierEvidenceUnavailableError):
        run_pi.require_confirmed_interactive_member(run_pi.interactive_member(missing_evidence, "pi-tui-1"), harness="pi")


@pytest.mark.parametrize("known,expected", [(True, "PASS"), (None, "BLOCKED")])
def test_tui_attach_claude_leg_launch_managed_sender_and_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, known: bool | None, expected: str
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unit-not-a-real-key")
    config_dir = tmp_path / "claude-ci"
    config_dir.mkdir()
    (config_dir / ".credentials.json").write_text("{}", encoding="utf-8")
    (config_dir / ".claude.json").write_text('{"hasCompletedOnboarding": true}', encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))

    run_attach = _load("run-tui-attach-manual.py", f"attach_claude_{expected}")
    launched: dict[str, str] = {}
    sent_from: list[str] = []
    marker: list[str] = []

    def fake_run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["tmux", "new-session"]:
            launched["session"] = cmd[cmd.index("-s") + 1]
            launched["name"] = cmd[cmd.index("--name") + 1]
        elif cmd[:2] == ["tmux", "list-panes"]:
            return subprocess.CompletedProcess(cmd, 0, "999\n" if "#{pane_pid}" in cmd else f"{launched['session']}\t0\n", "")
        elif cmd[:2] == ["tmux", "capture-pane"]:
            return subprocess.CompletedProcess(cmd, 0, marker[0] if marker else "", "")
        elif cmd[:2] == ["tmux", "has-session"]:
            return subprocess.CompletedProcess(cmd, 1, "", "")
        elif "init" in cmd and "--json" in cmd:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True, "running": True, "pid": 999}), "")
        elif "agent" in cmd and "create" in cmd:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True, "agent": {"uri": "agent:e2e:node-1:a.sender"}}), "")
        elif "message" in cmd and "send" in cmd:
            sent_from.append(cmd[cmd.index("--from") + 1])
            marker.extend(tok for tok in cmd[cmd.index("--summary") + 1].split() if tok.startswith("CLAUDE_TUI_MANUAL_"))
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True, "deliveries": [{"queued": False}]}), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(run_attach.subprocess, "run", fake_run)
    monkeypatch.setattr(run_attach, "ps_from_env", lambda _e: _ps(name=launched["name"], harness="claude", known=known))
    monkeypatch.setattr(run_attach.os, "kill", lambda _p, _s: None)
    monkeypatch.setattr(run_attach.time, "sleep", lambda _s: None)

    assert run_attach.run_claude(SimpleNamespace(attended=False), run_attach.time.monotonic() + 30.0) == expected
    if expected == "PASS":
        assert sent_from == ["agent:e2e:node-1:a.sender"]


@pytest.mark.parametrize("harness", ["pi", "codex"])
def test_loopback_wait_interactive_ready_confirms_and_blocks_on_missing_evidence(
    monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    runner = _load("run-real-harness-loopback.py", f"loopback_{harness}")
    monkeypatch.setattr(runner.time, "sleep", lambda _s: None)
    uri = f"agent:e2e:node-1:a.{harness}01"
    snapshots = iter(
        [
            _ps(name=f"worker-{harness}-interactive", uri=uri, harness=harness, known=False),
            _ps(name=f"worker-{harness}-interactive", uri=uri, harness=harness, known=True),
        ]
    )
    calls = 0

    def next_ps() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return next(snapshots)

    runner._wait_interactive_ready(SimpleNamespace(ps=next_ps), uri, harness)
    assert calls == 2

    unavailable = SimpleNamespace(ps=lambda: _ps(name=f"worker-{harness}-interactive", uri=uri, harness=harness, known=None))
    with pytest.raises(runner.CarrierEvidenceUnavailableError):
        runner._wait_interactive_ready(unavailable, uri, harness)


@pytest.mark.parametrize("health", [None, "unavailable", "stale", "resync-required"])
def test_unknown_or_stale_member_evidence_cannot_confirm_a_carrier(health: str | None) -> None:
    member = _load("_interactive_member.py", "carrier_health")
    status = _ps(known=True)
    status["agents"][0]["runState"]["observationHealth"] = health
    observed = member.observe_interactive_member(status, "worker", harness="claude")
    assert member.require_confirmed_interactive_member(observed) is None


def test_missing_agent_table_is_not_a_release_receipt() -> None:
    member = _load("_interactive_member.py", "member_release")
    with pytest.raises(member.InvalidMemberStatusError):
        member.observe_interactive_member({}, "worker", harness="claude")
