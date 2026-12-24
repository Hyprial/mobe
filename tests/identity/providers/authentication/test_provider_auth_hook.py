"""Turn-failure observer on the real pump's FAILED result path.

A ``stopReason=error`` or ``isError`` result is a normal FAILED result that
never raises.  These tests run the real ``StreamingTurnProcess`` and check what
the observer receives, and that it never decides the turn's latency.
"""

from __future__ import annotations
from mobe.core.app.application.wiring.delivery_hooks import recorded_codex_versions
from mobe.core.app.actor_custody import standalone_actor_host_registry

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from mobe.core.engine import AdmissionResult
from mobe.kernel import HarnessLaunchSpec
from mobe.core.edge.adapters.harness.codex.client import CodexAppServerProcess
from mobe.core.runtime.harness.streaming.process import StreamingTurnProcess
from mobe.core.runtime.harness.worker_channel import WorkerChannel

from tests.daemon.harnesses.pi.rpc.process.support import delivery

CLAUDE_AUTH_ERROR = "Failed to authenticate. API Error: 403 Request not allowed"


def _worker_channel(tmp_path: Path, name: str, runtime_context: object) -> WorkerChannel:
    return WorkerChannel(
        actor=f"agent:owner:node:{name}",
        session_ref=f"session-{name}",
        mobe_home=tmp_path / "home",
        state_dir=tmp_path / "state",
        mcp_server={},
        allowed_tools=(),
        runtime_context=runtime_context,
    )


def _drain_until(process: StreamingTurnProcess) -> list[Any]:
    deadline = time.monotonic() + 5.0
    results: list[Any] = []
    while time.monotonic() < deadline:
        results.extend(process.drain_results())
        if results:
            return results
        time.sleep(0.01)
    raise AssertionError("pump produced no result")


class _ClaudeAuthErrorClient:
    """claude-sdk shape: a result frame with is_error, no provider_error."""

    async def __aenter__(self) -> "_ClaudeAuthErrorClient":
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def query(self, prompt: str) -> None:
        del prompt

    async def interrupt(self) -> None:
        return None

    async def receive_response(self) -> Any:
        class _Outcome:
            result = CLAUDE_AUTH_ERROR
            is_error = True
            # no provider_error attribute at all

        yield _Outcome()


def test_managed_codex_failed_result_preserves_spec_and_runtime_context(
    tmp_path: Path,
) -> None:
    runtime_context = object()
    observed = []
    completed = threading.Event()

    def observer(failure, **fields):
        observed.append((failure, fields))
        completed.set()
        return AdmissionResult.ACCEPTED

    spec = HarnessLaunchSpec(
        harness="codex",
        name="codex-worker",
        headless=True,
        model_provider="openai",
        model="gpt-5",
    )
    process = CodexAppServerProcess(
        spec,
        client_factory=_ClaudeAuthErrorClient,
        worker_channel=_worker_channel(
            tmp_path, "codex-worker", runtime_context
        ),
        on_turn_failure_for_spec=observer,
        reconnect_delay_seconds=0.01,
    actor_host_fallback=standalone_actor_host_registry, recorded_codex_versions=recorded_codex_versions)
    try:
        assert process.enqueue(delivery("codex-auth", "synthetic"))
        assert _drain_until(process)
        assert completed.wait(30.0), "the turn failure observer was not called"
        assert observed == [
            (
                CLAUDE_AUTH_ERROR,
                {
                    "harness": "codex",
                    "provider": "openai",
                    "model": "gpt-5",
                    "worker": "codex-worker",
                    "runtime_context": runtime_context,
                },
            )
        ]
    finally:
        process.stop()


class _SuccessEchoClient:
    """A SUCCESSFUL reply whose text happens to contain the account marker."""

    async def __aenter__(self) -> "_SuccessEchoClient":
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def query(self, prompt: str) -> None:
        del prompt

    async def interrupt(self) -> None:
        return None

    async def receive_response(self) -> Any:
        class _Outcome:
            result = (
                "The model replied: 'Failed to authenticate. API Error: "
                "403 Request not allowed' is what the vendor would say."
            )
            is_error = False

        yield _Outcome()


def test_model_output_does_not_trigger_observer() -> None:
    """A COMPLETED result whose text holds the marker must not feed the hook.

    Only FAILED results carry provider/transport error text; a successful
    assistant reply is never classified (review round 2 B1 follow-up).
    """

    calls: list[str] = []

    def adapt(failure: str) -> None:
        calls.append(failure)

    process = StreamingTurnProcess(
        harness="claude",
        label="claude echo test",
        client_factory=_SuccessEchoClient,
        thread_name="test-claude-echo",
        on_turn_failure=adapt,
        reconnect_delay_seconds=0.01,
        reconnect_delay_max_seconds=0.05,
    actor_host_fallback=standalone_actor_host_registry)
    try:
        assert process.enqueue(delivery("delivery-echo", "echo the phrase"))
        _drain_until(process)  # the COMPLETED result arrived
        time.sleep(0.1)  # any (wrong) observer call would have happened by now
        assert calls == []
    finally:
        process.stop()


def test_blocked_observer_does_not_stall_turn_completion() -> None:
    """A hung observer must not decide the turn's latency (review r2 final).

    The observer is fire-and-forget on a dedicated thread; while it is blocked
    here, the pump must still complete the turn.  The mutation that awaits the
    observer makes this red: the result never drains before the 5s deadline.
    """

    release = threading.Event()
    calls: list[str] = []

    def blocking_observer(failure: str) -> None:
        calls.append(failure)
        release.wait(timeout=30)  # simulate a hung Lark HTTP call

    process = StreamingTurnProcess(
        harness="claude",
        label="blocked observer test",
        client_factory=_ClaudeAuthErrorClient,
        thread_name="test-blocked-observer",
        on_turn_failure=blocking_observer,
        reconnect_delay_seconds=0.01,
        reconnect_delay_max_seconds=0.05,
    actor_host_fallback=standalone_actor_host_registry)
    try:
        assert process.enqueue(delivery("delivery-blocked", "busy work"))
        results = _drain_until(process)  # completes while the observer blocks
        assert results, "turn did not complete while the observer was blocked"
        assert len(calls) == 1
    finally:
        release.set()  # unblock the observer so its drain thread can exit
        process.stop()


def test_auth_overload_retains_observation_without_blocking_turn_result():
    from mobe.core.engine import AdmissionResult

    overloaded, admitted = threading.Event(), threading.Event()
    release = threading.Event()
    calls = []

    def observer(failure):
        calls.append(failure)
        if not release.is_set():
            overloaded.set()
            return AdmissionResult.OVERLOADED
        admitted.set()
        return AdmissionResult.ACCEPTED

    process = StreamingTurnProcess(
        harness="claude", label="auth admission retry",
        client_factory=_ClaudeAuthErrorClient,
        thread_name="test-auth-admission-retry",
        on_turn_failure=observer,
        reconnect_delay_seconds=0.01,
    actor_host_fallback=standalone_actor_host_registry)
    try:
        assert process.enqueue(delivery("retry-observation", "synthetic"))
        assert overloaded.wait(30.0), "the observer did not report the overloaded admission"
        results = _drain_until(process)
        assert results and not admitted.is_set()
        release.set()
        assert admitted.wait(2)
        assert len(calls) >= 2
        assert set(calls) == {CLAUDE_AUTH_ERROR}
    finally:
        release.set()
        process.stop()


def test_full_observer_queue_drains_and_exits_after_process_stop(monkeypatch):
    from mobe.core.runtime.harness.streaming import process as streaming

    monkeypatch.setattr(streaming, "_TURN_FAILURE_OBSERVER_QUEUE_MAX", 1)
    entered, release = threading.Event(), threading.Event()
    seen = []

    def observer(failure):
        seen.append(failure)
        if failure == "first":
            entered.set()
            assert release.wait(3)

    process = StreamingTurnProcess(
        harness="claude", label="observer shutdown",
        client_factory=_ClaudeAuthErrorClient,
        thread_name="test-observer-shutdown",
        on_turn_failure=observer,
    actor_host_fallback=standalone_actor_host_registry)
    try:
        process._dispatch_turn_failure("first")
        assert entered.wait(30.0), "the first observer call was not entered"
        process._dispatch_turn_failure("second")
        assert process._observer_queue.full()
        with pytest.raises(RuntimeError, match="failure observer did not drain"):
            process.stop()
        assert process._observer_thread.is_alive()
        process._dispatch_turn_failure("after-close")
        release.set()
        process.stop()
        assert not process._observer_thread.is_alive()
        assert seen == ["first", "second"]
    finally:
        release.set()
        process.stop()
        if process._observer_thread.is_alive():
            process._observer_queue.put(streaming._OBSERVER_STOP, timeout=1)
            process._observer_thread.join(1)
