"""Stop-path confirmation and idle-core isolation regression tests (#2827 Phase B).

Covers all six stop-path alignment items and three hard constraints locked with
gatekeeper review:
1. Fresh terminal.get returning UNKNOWN evidence refuses stop without kill/rm or untracking.
2. ended_only=True encountering a live terminal raises a dedicated refusal rather than
   returning silently, preserving MemberProcess.stop, MemberProcess._settle_end across
   repeated liveness() calls, and Codex _undo_launch directories; unrelated RuntimeError
   is never swallowed by _settle_end.
3. HcAgentTerminals.stop refuses the entire request before any kill/rm when any row has
   UNKNOWN evidence, and distinguishes explicit hc RPC refusals from unconfirmed stops.
4. stop_member_terminal checks terminal.kill result state against live and keeps
   _tracked intact whenever kill or rm fails.
5 & 6. Idle core shutdown failure or lingering socket after confirmed member kill/rm
   logs a warning and preserves real core running state without reversing member stop.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import logging
import os
from pathlib import Path
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.terminals.acquisition.lock import HcLock, HcTargetSpec
from mobe.core.app.terminals.agents import HcAgentTerminals
from mobe.core.app.terminals.client.protocol import HcRpcError, HcTransportError
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.core.app.terminals.connector import codex as codex_connector
from mobe.core.app.terminals.connector.process import MemberProcess
from mobe.core.app.terminals.supervisor import supervisor as supervisor_mod
from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
from mobe.core.runtime.ports import (
    AgentTerminalError,
    MemberTerminalKey,
    ObservedTerminal,
    TerminalEvidence,
)
from mobe.kernel import HarnessLaunchSpec, ProcessLivenessState
from tests.daemon.terminals.fake_hc.server import FakeHcServer, fake_hc_endpoint
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path


@dataclass(frozen=True)
class _FakeChannel:
    actor: str
    session_ref: str


class _FakeDesired:
    def __init__(self, spec: HarnessLaunchSpec, token: str, *, receipts: tuple[object, ...] = ()) -> None:
        self.spec = spec
        self.token = token
        self.active = True
        self.receipts = receipts
        self.shelve_calls = 0
        self.shelve_error: Exception | None = None

    def load(self):
        key = f"harness:{self.spec.harness}:{self.spec.member or self.spec.name}"
        resource = SimpleNamespace(
            domain="harness",
            active=self.active,
            resource_key=key,
            resource_token=self.token,
        )
        return SimpleNamespace(
            harnesses=(self.spec,) if self.active else (),
            lifecycle_resources=(resource,),
            lifecycle_receipts=self.receipts,
        )

    def shelve_terminal_launch(self, _row, tok: str) -> bool:
        self.shelve_calls += 1
        if self.shelve_error is not None:
            raise self.shelve_error
        if not self.active or tok != self.token:
            return False
        self.active = False
        return True


def _lock(version: str = "0.1.22") -> HcLock:
    return HcLock(
        version=version,
        generation=1,
        targets={"linux-x86_64": HcTargetSpec("https://example.test/hc", "0" * 64, 1)},
    )


def _unconfirmed_exc():
    return getattr(supervisor_mod, "TerminalStopUnconfirmedError", RuntimeError)


def _refused_exc():
    return getattr(supervisor_mod, "TerminalStopRefusedError", _unconfirmed_exc())


def _start_tracked_terminal(tmp_path: Path, *, client_factory=None):
    endpoint = fake_hc_endpoint(tmp_path / "state" / "hc" / "core" / "hc.sock")
    server = FakeHcServer(endpoint)
    supervisor = PrivateCoreSupervisor(
        tmp_path,
        lock=_lock(),
        client_factory=client_factory or (lambda path: HcClient(path, timeout=2.0)),
    )
    try:
        launch_id = uuid4()
        terminal = supervisor.ensure_running_and_run_terminal(
            ["claude"],
            agent_id="agent-1",
            member="worker",
            role="tui",
            spec_digest="digest-1",
            launch_id=launch_id,
        )
        key = MemberTerminalKey("agent-1", "worker", "tui")
        snapshot = supervisor.member_snapshot(key)
        assert snapshot is not None and len(snapshot) == 1
        observed = snapshot[0]
        return server, supervisor, key, launch_id, terminal, observed
    except BaseException:
        supervisor.close_for_daemon_shutdown()
        server.close()
        raise


def _make_member_process(tmp_path: Path, supervisor, observed, *, evidence_seq):
    directory = tmp_path / "member-dir"
    directory.mkdir(parents=True, exist_ok=True)
    sentinel = directory / "session-ref"
    sentinel.write_text("sess-1", encoding="utf-8")
    spec = HarnessLaunchSpec("claude", "worker", member="worker", session_ref="sess-1", status="running")
    desired = _FakeDesired(spec, "tok-1")
    forgotten: list[object] = []
    detached: list[tuple[str, object]] = []
    app = SimpleNamespace(
        stop_event=threading.Event(),
        desired_state=desired,
        _member_terminal_bindings={},
        _agent_liveness=SimpleNamespace(release=lambda *_args, **_kwargs: None),
    )
    connector = SimpleNamespace(
        app=app,
        desired=desired,
        notices=SimpleNamespace(detach=lambda actor, obs: detached.append((actor, obs))),
        forget=lambda proc: forgotten.append(proc),
    )
    process = MemberProcess(
        connector,
        supervisor,
        replace(observed, process_pid=os.getpid()),
        spec,
        "tok-1",
        _FakeChannel("agent:owner:node:worker", "sess-1"),
        directory,
    )
    process.launch_binding = None
    remaining = list(evidence_seq)
    process._observed = lambda: remaining.pop(0) if len(remaining) > 1 else remaining[0]
    return process, desired, directory, sentinel, forgotten


def test_stop_member_terminal_refuses_unknown_fresh_get_without_kill_rm_or_untracking(
    tmp_path: Path,
) -> None:
    def factory(path: Path) -> HcClient:
        client = HcClient(path, timeout=2.0)
        original_get = client.terminal_get

        def unknown_get(ref: str):
            record = original_get(ref)
            return replace(record, state="finished", reason="unrecognized-hc-reason")

        client.terminal_get = unknown_get
        return client

    server, supervisor, _key, _launch_id, terminal, observed = _start_tracked_terminal(
        tmp_path, client_factory=factory
    )
    try:
        before_methods = [frame["method"] for frame in server.frames]
        with pytest.raises(_unconfirmed_exc()):
            supervisor.stop_member_terminal(observed)
        after_methods = [frame["method"] for frame in server.frames][len(before_methods):]
        assert "terminal.kill" not in after_methods
        assert "terminal.rm" not in after_methods
        assert terminal.address in supervisor.snapshot().tracked_terminals
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_stop_member_terminal_ended_only_refuses_live_without_kill_rm_or_untracking(
    tmp_path: Path,
) -> None:
    server, supervisor, _key, _launch_id, terminal, observed = _start_tracked_terminal(tmp_path)
    try:
        ended_obs = replace(observed, evidence=TerminalEvidence.PROGRAM_ENDED)
        before_methods = [frame["method"] for frame in server.frames]
        with pytest.raises(_refused_exc()):
            supervisor.stop_member_terminal(ended_obs, ended_only=True)
        after_methods = [frame["method"] for frame in server.frames][len(before_methods):]
        assert "terminal.kill" not in after_methods
        assert "terminal.rm" not in after_methods
        assert terminal.address in supervisor.snapshot().tracked_terminals
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_member_process_stop_preserves_tracking_and_dir_when_ended_only_refused(
    tmp_path: Path,
) -> None:
    server, supervisor, _key, _launch_id, terminal, observed = _start_tracked_terminal(tmp_path)
    try:
        process, _desired, directory, sentinel, forgotten = _make_member_process(
            tmp_path, supervisor, observed, evidence_seq=[TerminalEvidence.PROGRAM_ENDED]
        )
        with pytest.raises(_refused_exc()):
            process.stop()
        assert process._closed is False
        assert forgotten == []
        assert directory.exists() and sentinel.exists()
        assert terminal.address in supervisor.snapshot().tracked_terminals
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_member_process_liveness_after_stop_refusal_keeps_state_and_does_not_swallow_runtime_error(
    tmp_path: Path,
) -> None:
    server, supervisor, _key, _launch_id, terminal, observed = _start_tracked_terminal(tmp_path)
    try:
        process, desired, directory, sentinel, forgotten = _make_member_process(
            tmp_path,
            supervisor,
            observed,
            evidence_seq=[TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.PROGRAM_ENDED],
        )
        first = process.liveness()
        second = process.liveness()
        assert first.state is ProcessLivenessState.UNKNOWN
        assert second.state is ProcessLivenessState.UNKNOWN
        assert desired.shelve_calls == 0
        assert desired.active is True
        assert process._closed is False
        assert forgotten == []
        assert directory.exists() and sentinel.exists()
        assert terminal.address in supervisor.snapshot().tracked_terminals

        assert hasattr(supervisor_mod, "TerminalStopUnconfirmedError")

        def unrelated_failure(_obs, *, ended_only=False):
            raise RuntimeError("unrelated bug")

        supervisor.stop_member_terminal = unrelated_failure
        with pytest.raises(RuntimeError, match="unrelated bug"):
            process.liveness()
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_codex_undo_launch_refuses_unknown_and_ended_only_live_without_deleting_dir(
    tmp_path: Path,
) -> None:
    unknown_dir = tmp_path / "codex-unknown"
    unknown_dir.mkdir()
    launch_id = uuid4()
    key = MemberTerminalKey("agent-1", "worker", "tui")
    unknown_row = ObservedTerminal(
        key, "t1", TerminalEvidence.UNKNOWN, spec_digest="d1", core_id="c1", launch_id=launch_id.hex
    )
    stop_calls: list[object] = []
    fake_sup = SimpleNamespace(
        member_snapshot=lambda _k: (unknown_row,),
        stop_member_terminal=lambda row, **_kw: stop_calls.append(row),
    )
    with pytest.raises(_unconfirmed_exc()):
        codex_connector._undo_launch(fake_sup, key, launch_id, unknown_dir)
    assert stop_calls == []
    assert unknown_dir.exists()

    server, supervisor, real_key, real_launch_id, _terminal, observed = _start_tracked_terminal(
        tmp_path / "u"
    )
    try:
        ended_dir = tmp_path / "codex-ended-live"
        ended_dir.mkdir()
        stale_ended = replace(observed, evidence=TerminalEvidence.PROGRAM_ENDED)
        supervisor.member_snapshot = lambda _k: (stale_ended,)
        with pytest.raises(_refused_exc()):
            codex_connector._undo_launch(supervisor, real_key, real_launch_id, ended_dir)
        assert ended_dir.exists()
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_hc_agent_terminals_stop_refuses_any_unknown_before_kill_and_distinguishes_rpc_refusal() -> None:
    key = MemberTerminalKey("agent-1", "worker", "tui")
    live_row = ObservedTerminal(key, "t1", TerminalEvidence.LIVE, spec_digest="d1", core_id="c1", launch_id="l1")
    unknown_row = ObservedTerminal(key, "t2", TerminalEvidence.UNKNOWN, spec_digest="d1", core_id="c1", launch_id="l2")
    stop_calls: list[str] = []

    sup_mixed = SimpleNamespace(
        member_snapshot=lambda _k: (live_row, unknown_row),
        stop_member_terminal=lambda row: stop_calls.append(row.ref),
    )
    with pytest.raises(AgentTerminalError, match="Cannot confirm"):
        HcAgentTerminals(sup_mixed).stop(key)
    assert stop_calls == []

    def rpc_refuse(_row):
        raise HcRpcError(-32000, "terminal is live", kind="live")

    sup_rpc = SimpleNamespace(member_snapshot=lambda _k: (live_row,), stop_member_terminal=rpc_refuse)
    with pytest.raises(AgentTerminalError, match="hc refused.*live"):
        HcAgentTerminals(sup_rpc).stop(key)

    def unconfirmed(_row):
        raise _unconfirmed_exc()("state uncertain")

    sup_uncertain = SimpleNamespace(member_snapshot=lambda _k: (live_row,), stop_member_terminal=unconfirmed)
    with pytest.raises(AgentTerminalError, match="Cannot confirm"):
        HcAgentTerminals(sup_uncertain).stop(key)


def test_stop_member_terminal_checks_kill_result_and_keeps_tracked_on_kill_or_rm_failure(
    tmp_path: Path,
) -> None:
    def still_live_factory(path: Path) -> HcClient:
        client = HcClient(path, timeout=2.0)
        original_kill = client.terminal_kill

        def fake_kill(address: str):
            record = original_kill(address)
            return replace(record, state="live")

        client.terminal_kill = fake_kill
        return client

    server, supervisor, _key, _launch_id, terminal, observed = _start_tracked_terminal(
        tmp_path / "k", client_factory=still_live_factory
    )
    try:
        before_methods = [frame["method"] for frame in server.frames]
        with pytest.raises(_unconfirmed_exc()):
            supervisor.stop_member_terminal(observed)
        after_methods = [frame["method"] for frame in server.frames][len(before_methods):]
        assert "terminal.kill" in after_methods
        assert "terminal.rm" not in after_methods
        assert terminal.address in supervisor.snapshot().tracked_terminals
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()

    def rm_fail_factory(path: Path) -> HcClient:
        client = HcClient(path, timeout=2.0)

        def fail_rm(_address: str):
            raise HcRpcError(-32000, "live", kind="live")

        client.terminal_rm = fail_rm
        return client

    server2, supervisor2, _key2, _launch_id2, terminal2, observed2 = _start_tracked_terminal(
        tmp_path / "r", client_factory=rm_fail_factory
    )
    try:
        with pytest.raises(HcRpcError):
            supervisor2.stop_member_terminal(observed2)
        assert terminal2.address in supervisor2.snapshot().tracked_terminals
    finally:
        supervisor2.close_for_daemon_shutdown()
        server2.close()


def test_idle_core_stop_failure_does_not_reverse_member_stop_or_falsify_core_state(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, supervisor, _key, _launch_id, terminal, observed = _start_tracked_terminal(tmp_path / "e")
    try:
        assert supervisor._client is not None
        monkeypatch.setattr(
            supervisor._client,
            "server_stop",
            lambda: (_ for _ in ()).throw(HcTransportError("idle stop connection failed")),
        )
        with caplog.at_level(logging.WARNING):
            supervisor.stop_member_terminal(observed)
        snap = supervisor.snapshot()
        assert terminal.address not in snap.tracked_terminals
        assert snap.running is True
        assert any("idle server.stop failed" in msg for msg in snap.runtime_cleanup_warnings)
        assert any("idle server.stop failed" in rec.message for rec in caplog.records)
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()

    server2, supervisor2, _key2, _launch_id2, terminal2, observed2 = _start_tracked_terminal(tmp_path / "s")
    try:
        supervisor2._startup_timeout = 0.05
        monkeypatch.setattr(supervisor_mod, "probe_socket_alive", lambda _path: True)
        with caplog.at_level(logging.WARNING):
            supervisor2.stop_member_terminal(observed2)
        snap2 = supervisor2.snapshot()
        assert terminal2.address not in snap2.tracked_terminals
        assert snap2.running is True
        assert any("core socket alive" in msg for msg in snap2.runtime_cleanup_warnings)
    finally:
        supervisor2.close_for_daemon_shutdown()
        server2.close()


def test_settle_end_defers_while_same_token_receipt_is_in_flight(tmp_path: Path) -> None:
    server, supervisor, _key, _launch_id, _terminal, observed = _start_tracked_terminal(tmp_path)
    try:
        stop_calls: list[object] = []
        supervisor.stop_member_terminal = lambda row, **_kw: stop_calls.append(row)
        process, desired, _directory, _sentinel, _forgotten = _make_member_process(
            tmp_path,
            supervisor,
            observed,
            evidence_seq=[TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.PROGRAM_ENDED],
        )
        receipt = SimpleNamespace(
            domain="harness",
            resource_key="harness:claude:worker",
            completed=False,
            provenance=SimpleNamespace(resource_token="tok-1"),
        )
        desired.receipts = (receipt,)

        assert process.liveness().state is ProcessLivenessState.UNKNOWN
        assert stop_calls == []
        assert desired.shelve_calls == 0
        assert desired.active is True

        desired.receipts = ()
        assert process.liveness().state is ProcessLivenessState.DEAD
        assert len(stop_calls) == 1
        assert desired.shelve_calls == 1
        assert desired.active is False
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_settle_end_retries_shelve_on_absent_after_terminal_removal_when_persistence_fails(
    tmp_path: Path,
) -> None:
    server, supervisor, _key, _launch_id, _terminal, observed = _start_tracked_terminal(tmp_path)
    try:
        stop_calls: list[object] = []
        supervisor.stop_member_terminal = lambda row, **_kw: stop_calls.append(row)
        process, desired, _directory, _sentinel, _forgotten = _make_member_process(
            tmp_path,
            supervisor,
            observed,
            evidence_seq=[
                TerminalEvidence.PROGRAM_ENDED,
                TerminalEvidence.ABSENT,
                TerminalEvidence.ABSENT,
            ],
        )
        desired.shelve_error = OSError("transient disk error")

        assert process.liveness().state is ProcessLivenessState.UNKNOWN
        assert len(stop_calls) == 1
        assert desired.shelve_calls == 1
        assert process._closed is False

        assert process.liveness().state is ProcessLivenessState.UNKNOWN
        assert len(stop_calls) == 1
        assert desired.shelve_calls == 2
        assert process._closed is False

        desired.shelve_error = None
        assert process.liveness().state is ProcessLivenessState.DEAD
        assert len(stop_calls) == 1
        assert desired.shelve_calls == 3
        assert desired.active is False
        assert process._closed is True
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()
