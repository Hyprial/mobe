"""Provider-level errors must surface verbatim and stop retry amplification.

Card 260 / spec 2026-09-04: two machines, two providers, one shape.  pi's
``agent_end`` carried an assistant message with ``stopReason:"error"`` and the
provider's own ``errorMessage`` ("fetch failed" on openai-codex; an OAuth
refresh failure on kimi), while mobe reported only "pi returned no final
assistant text" and retried by attempt count alone.  The reason was in hand
on the same message object and was thrown away; the retries could not heal an
expired token, so they multiplied cost without any chance of success
(f2lt: three turns, two of them inside seven seconds).

The stub shapes below are copied verbatim from the two incident session
files (``~/.pi/agent/sessions/...f2lt.../2026-09-04T01-57-56...jsonl`` and
the crh session behind reviewer message 68630233) -- empty ``content``,
all-zero ``usage``, ``stopReason:"error"`` -- because the bug was precisely
that fields riding on that message were never read.
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from mobe.core.runtime.harness.streaming import StreamingTurnProcess
from mobe.core.runtime.harness.turn_delivery.turn.turn_ports import (
    EnqueueTurnCommand,
    TurnDeliveryProjection,
)
from mobe.core.runtime.harness.turn_delivery.turn.turn_runtime import TurnRuntime

from tests.daemon.harnesses.pi.rpc.process.support import delivery

KIMI_OAUTH = (
    "OAuth refresh failed for kimi-coding: Kimi Code token refresh "
    "unauthorized (status 400): The provided authorization grant is invalid"
)


def _wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition never held")


# --- box 1: the verbatim provider text is the failure reason ----------------


# --- box 3: worker.turn.failed carries reason + providerError ---------------


# --- box 1 negative: the truly empty reply keeps the old path ---------------


# --- box 2: the retry decision knows the error category ---------------------


def _runtime_with_recorder(
    max_attempts: int,
) -> tuple[TurnRuntime, list[tuple[bool, int]], list[tuple[int, int]]]:
    started: list[tuple[int, int]] = []
    decisions: list[tuple[bool, int]] = []
    runtime = TurnRuntime(
        name="provider-category",
        max_delivery_attempts=max_attempts,
        io_submit=lambda generation, version, delivery: started.append(
            (generation, version)
        ),
        io_interrupt=lambda generation, version, correlation, delivery: None,
        io_close=lambda generation, version, correlation: None,
        io_abort=lambda generation, ready: ready(),
        io_failure_decision=(
            lambda generation, version, delivery, retry, attempt, error: (
                decisions.append((retry, attempt))
            )
        ),
    actor_host_fallback=standalone_actor_host_registry)
    return runtime, decisions, started


@pytest.mark.parametrize(
    "error_text",
    [
        "429 too many requests",
        "HTTP 429 rate_limit: slow down",
        "quota exceeded for this billing period",
    ],
)
def test_rate_limit_text_is_terminal_on_first_attempt(error_text: str) -> None:
    """§8.2: an exhausted rate limit cannot heal inside one turn.

    Retrying it only multiplies real model-vendor calls; the durable inbox
    owns retry with backoff, and pi's own retry layers are capped at zero
    for a managed launch.
    """

    runtime, decisions, started = _runtime_with_recorder(3)
    try:
        runtime.submit(_enqueue("one"))
        _wait_until(lambda: bool(started))
        generation, version = started[0]
        runtime.fail_io(
            generation=generation,
            version=version,
            delivery_id="one",
            error=error_text,
        )
        _wait_until(lambda: bool(decisions))
        assert decisions == [(False, 1)]
    finally:
        runtime.drain(1.0)


def test_kimi_oauth_text_is_terminal_on_first_attempt() -> None:
    """Auth/expired-class text: retrying an invalid grant can never succeed."""

    runtime, decisions, started = _runtime_with_recorder(3)
    try:
        runtime.submit(_enqueue("one"))
        _wait_until(lambda: bool(started))
        generation, version = started[0]
        runtime.fail_io(
            generation=generation,
            version=version,
            delivery_id="one",
            error=KIMI_OAUTH,
        )
        _wait_until(lambda: bool(decisions))
        assert decisions == [(False, 1)]
    finally:
        runtime.drain(1.0)


@pytest.mark.parametrize(
    "error_text",
    [
        "wire disconnected",
        "request timeout",
        "service unavailable",
        "fetch failed",
    ],
)
def test_non_auth_failures_keep_the_attempt_budget(error_text: str) -> None:
    """Everything outside the auth and usage-limit lists retries as before.

    The parametrized strings are the ones a too-broad table would most
    easily swallow (review round 2 B2): timeouts, vendor 5xx, and network
    fetch wording are transient classes -- pi's own retryable table carries
    "fetch failed" verbatim -- so the budget must run in full for them:
    [(True,1),(True,2),(False,3)].  A 429 is deliberately NOT here: §8.2
    moved rate limits to the terminal class (see the test below).
    """

    runtime, decisions, started = _runtime_with_recorder(3)
    try:
        runtime.submit(_enqueue("one"))
        _wait_until(lambda: bool(started))
        generation, version = started[0]
        for expected_attempt in (1, 2, 3):
            runtime.fail_io(
                generation=generation,
                version=version,
                delivery_id="one",
                error=error_text,
            )
            _wait_until(lambda: len(decisions) >= expected_attempt)
        assert decisions == [(True, 1), (True, 2), (False, 3)]
    finally:
        runtime.drain(1.0)


def _enqueue(identifier: str) -> EnqueueTurnCommand:
    return EnqueueTurnCommand(
        correlation_id=f"correlation-{identifier}",
        delivery=TurnDeliveryProjection(
            delivery_id=identifier,
            conversation_id="conversation",
            sender="sender",
            recipient="recipient",
            message=f"prompt-{identifier}",
        ),
    )


# --- ruling follow-up: both _log_turn sites, with and without fields ------


class _Recorder:
    """Capture structured log calls as the daemon's logger receives them."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self._lock = threading.Lock()

    def info(self, event: str, **fields: Any) -> None:
        with self._lock:
            self.events.append((event, fields))

    def __getattr__(self, _name: str) -> Any:
        return lambda *_a, **_k: None

    def failures(self) -> list[dict[str, Any]]:
        with self._lock:
            return [f for event, f in self.events if event == "worker.turn.failed"]


class _GenericErrorOutcomeClient:
    """A harness whose error result has no provider_error provenance.

    This is the claude/codex shape through the same StreamingTurnProcess
    pump: the outcome object simply lacks the attribute.  The ruling: the
    shared _log_turn call must not break or write placeholder fields for
    harnesses that never produce a provider error.
    """

    async def __aenter__(self) -> "_GenericErrorOutcomeClient":
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def query(self, prompt: str) -> None:
        del prompt

    async def interrupt(self) -> None:
        return None

    async def receive_response(self) -> Any:
        class _Outcome:
            result = "403 permission_error: weekly quota exhausted"
            is_error = True
            # no provider_error attribute at all

        yield _Outcome()


class _DyingClient:
    """A harness transport that dies mid-turn (the exception-path site).

    """

    failure_text: str = "wire disconnected"

    async def __aenter__(self) -> "_DyingClient":
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def query(self, prompt: str) -> None:
        del prompt

    async def interrupt(self) -> None:
        return None

    async def receive_response(self) -> Any:
        raise ConnectionError(type(self).failure_text)
        yield  # pragma: no cover - marks this as an async generator


def _streaming_process(client_factory: Any, recorder: _Recorder) -> StreamingTurnProcess:
    return StreamingTurnProcess(
        harness="pi",
        label="test pi",
        client_factory=client_factory,
        thread_name="test-provider-log-fields",
        logger=recorder,  # type: ignore[arg-type]
        reconnect_delay_seconds=0.01,
        reconnect_delay_max_seconds=0.05,
        max_delivery_attempts=3,
    actor_host_fallback=standalone_actor_host_registry)


def test_result_failure_without_provider_error_omits_the_fields() -> None:
    """Ruling condition 1, result-path site: omit, never a None placeholder."""

    recorder = _Recorder()
    process = _streaming_process(_GenericErrorOutcomeClient, recorder)
    try:
        assert process.enqueue(delivery("delivery-generic", "busy work"))
        _wait_until(lambda: bool(recorder.failures()))
        [record] = recorder.failures()
        assert "weekly quota exhausted" in str(record.get("failure", ""))
        assert "providerError" not in record
        assert "reason" not in record
    finally:
        process.stop()


def test_exception_failure_with_provider_marker_logs_provider_error() -> None:
    """Ruling condition 2, exception-path site: the marker table applies.

    The crh shape reaches this site as a transport exception whose text
    carries the provider's words (pi exiting on fetch failures).  The event
    must quote it and, because the same table decides retryability, the
    attempt must already be terminal at 1.
    """

    class _AuthExpired(_DyingClient):
        # Auth-class wording survives in the exception text (a provider
        # process dying on an expired credential), so the marker table
        # still applies on this path; network wording no longer does
        # (review round 2 B1).
        failure_text = (
            "pi RPC session exited unexpectedly: "
            "unauthorized (401): OAuth token refresh failed"
        )

    recorder = _Recorder()
    process = _streaming_process(_AuthExpired, recorder)
    try:
        assert process.enqueue(delivery("delivery-crash", "busy work"))
        _wait_until(lambda: bool(recorder.failures()))
        [record] = recorder.failures()
        assert record["providerError"] == _AuthExpired.failure_text
        assert record["reason"] == "provider error"
        assert record["attempt"] == 1
        assert _AuthExpired.failure_text in str(record.get("failure", ""))
    finally:
        process.stop()


def test_exception_failure_without_marker_omits_the_fields() -> None:
    """Ruling condition 2, exception-path site: plain failures unchanged."""

    recorder = _Recorder()
    process = _streaming_process(_DyingClient, recorder)
    try:
        assert process.enqueue(delivery("delivery-plain", "busy work"))
        # No marker ⇒ the attempt budget runs in full: three failures, not
        # one -- the negative mirror of the terminal-at-1 case above.
        _wait_until(lambda: len(recorder.failures()) >= 3)
        records = recorder.failures()
        assert [record["attempt"] for record in records] == [1, 2, 3]
        for record in records:
            assert record["failure"] == "wire disconnected"
            assert "providerError" not in record
            assert "reason" not in record
    finally:
        process.stop()
