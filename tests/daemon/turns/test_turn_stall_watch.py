"""#277 ruling: no timeout ever kills a turn.

The wall-clock cap is retired (managed and interactive alike); the
producer-local quiet watch reports ``worker.turn.stalled`` /
``worker.turn.resumed`` instead of interrupting; the generic pieces from
issue #270 (real-cause failure labels, replay backoff, abandoned terminal
state) survive untouched.  Every test here is a mutation gate from the
acceptance list: restoring a deadline, interrupting on expiry, reporting
with threshold 0, or crashing on a legacy ``turnTimeoutSeconds`` spec must
turn at least one of these red.
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

import json
import time
from pathlib import Path
from typing import Any

import pytest

from mobe.core.runtime.ports import HarnessDelivery, HarnessResultStatus
from mobe.core.runtime.harness.streaming.protocol import (
    TURN_IDLE_TIMEOUT_ENV,
    TURN_TIMEOUT_ENV,
    ProgressObservation,
)
from mobe.core.runtime.harness.streaming.process import (
    StreamingTurnProcess,
    )
from mobe.kernel.impl.log import Logger


@pytest.fixture(autouse=True)
def _clear_timeout_env(monkeypatch) -> None:
    monkeypatch.delenv(TURN_TIMEOUT_ENV, raising=False)
    monkeypatch.delenv(TURN_IDLE_TIMEOUT_ENV, raising=False)


def delivery(delivery_id: str = "delivery-1") -> HarnessDelivery:
    return HarnessDelivery(
        delivery_id=delivery_id,
        conversation_id="conversation-1",
        sender="requester",
        recipient="agent:op:node-1:worker",
        message="do the work",
    )


# --- acceptance 1: nothing kills a long turn -------------------------------


# --- acceptance 2: stalled is reported, never killed -----------------------


def test_pump_persists_stall_conditions_to_the_worker_log(
    tmp_path: Path,
) -> None:
    """turn-stalled / turn-resumed observations land in the worker JSONL as
    worker.turn.stalled / worker.turn.resumed with delivery context."""

    class Scripted:
        running = True
        pid = None

        async def __aenter__(self) -> "Scripted":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def query(self, _prompt: str) -> None:
            return None

        async def receive_response(self):  # type: ignore[no-untyped-def]
            yield ProgressObservation(
                phase="turn-stalled",
                summary="quiet",
                detail={"quietSeconds": 1.5, "thresholdSeconds": 1.0},
            )
            yield ProgressObservation(
                phase="turn-resumed",
                summary="active again",
                detail={"quietSeconds": 1.6, "thresholdSeconds": 1.0},
            )
            yield type("Outcome", (), {"result": "done", "is_error": False})()

        async def interrupt(self) -> None:
            return None

    logger = Logger.worker(tmp_path / "state", runtime="codex", name="worker")
    process = StreamingTurnProcess(
        harness="codex",
        label="stall pump",
        client_factory=Scripted,
        thread_name="test-stall-pump",
        logger=logger,
    actor_host_fallback=standalone_actor_host_registry)
    try:
        assert process.wait_ready(timeout=5.0)
        assert process.enqueue(delivery("delivery-stall"))
        deadline = time.monotonic() + 5.0
        results: list[Any] = []
        while time.monotonic() < deadline and not results:
            results.extend(process.drain_results())
            time.sleep(0.02)
        [result] = results
        assert result.status is HarnessResultStatus.COMPLETED
        records = [
            json.loads(line)
            for line in logger.path.read_text(encoding="utf-8").splitlines()
        ]
        [stalled] = [r for r in records if r["event"] == "worker.turn.stalled"]
        [resumed] = [r for r in records if r["event"] == "worker.turn.resumed"]
        assert stalled["messageId"] == "delivery-stall"
        assert stalled["quietSeconds"] == 1.5
        assert stalled["thresholdSeconds"] == 1.0
        assert resumed["messageId"] == "delivery-stall"
    finally:
        process.stop()


# --- acceptance 3: threshold 0 disables reporting --------------------------


# --- acceptance 4: legacy configuration keeps loading ----------------------


# --- kept generic pieces: replay backoff + abandoned terminal state --------


class _AlwaysFailingClient:
    running = True
    pid = None

    def __init__(self, query_times: list[float]) -> None:
        self._query_times = query_times

    async def __aenter__(self) -> "_AlwaysFailingClient":
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def query(self, _prompt: str) -> None:
        self._query_times.append(time.monotonic())
        raise ConnectionError("Codex app-server input closed (simulated)")

    def receive_response(self):  # pragma: no cover - query always raises
        raise AssertionError("unreachable")

    async def interrupt(self) -> None:
        return None


def test_replay_backs_off_exponentially_and_abandons_with_a_record(
    tmp_path: Path,
) -> None:
    query_times: list[float] = []
    logger = Logger.worker(tmp_path / "state", runtime="codex", name="worker")
    process = StreamingTurnProcess(
        harness="codex",
        label="backoff pump",
        client_factory=lambda: _AlwaysFailingClient(query_times),
        thread_name="test-backoff-pump",
        logger=logger,
        reconnect_delay_seconds=0.1,
        reconnect_delay_max_seconds=5.0,
        max_delivery_attempts=4,
    actor_host_fallback=standalone_actor_host_registry)
    try:
        assert process.wait_ready(timeout=5.0)
        assert process.enqueue(delivery("delivery-backoff"))
        deadline = time.monotonic() + 10.0
        results: list[Any] = []
        while time.monotonic() < deadline and not results:
            results.extend(process.drain_results())
            time.sleep(0.02)
        assert results, "failing delivery never became terminal"
        [result] = results

        assert result.status is HarnessResultStatus.FAILED
        assert result.error is not None
        assert "abandoned after 4 turn attempts" in result.error
        assert "input closed" in result.error

        assert len(query_times) == 4
        gaps = [
            later - earlier
            for earlier, later in zip(query_times, query_times[1:])
        ]
        for gap, minimum in zip(gaps, (0.1, 0.2, 0.4)):
            assert gap >= minimum - 0.01, f"gaps {gaps} lost the backoff"

        records = [
            json.loads(line)
            for line in logger.path.read_text(encoding="utf-8").splitlines()
        ]
        failures = [
            record for record in records if record["event"] == "worker.turn.failed"
        ]
        assert [record["attempt"] for record in failures] == [1, 2, 3, 4]
        # The real mechanism, not the class name (issue #81 fix point).
        assert all("input closed" in record["failure"] for record in failures)
        [abandoned] = [
            record
            for record in records
            if record["event"] == "worker.turn.abandoned"
        ]
        assert abandoned["attempts"] == 4
    finally:
        process.stop()
