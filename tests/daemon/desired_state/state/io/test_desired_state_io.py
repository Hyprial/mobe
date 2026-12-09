"""Desired-state I/O lane: request typing, completion handoff, late joins.

S9 layer F3 (2026-12-09) deleted the session effect operation these cases
drove, and with it the store-side cost origin pass-through; the cases now
drive ``SYNC_HARNESS_SESSION_REFS``, and the origin only labels the lane's
own cost rows.
"""

from __future__ import annotations

import threading
import time

import pytest

from mobe.core.engine import AdmissionResult
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.core.app.state_persistence.impl.desired_state_io import (
    DesiredStateIoCompleted,
    DesiredStateIoPort,
    DesiredStateIoRequest,
    DesiredStateOperation,
)
from mobe.core.app.state_persistence import (
    StateCommandCompleted,
    StateCostOrigin,
    StatePersistenceTimeout,
)


def test_port_requires_an_actor_host() -> None:
    with pytest.raises(ValueError, match="desired-state I/O requires an actor host"):
        DesiredStateIoPort(object(), complete=lambda event: AdmissionResult.ACCEPTED)


def test_request_refuses_an_untyped_cost_origin() -> None:
    with pytest.raises(TypeError, match="cost_origin must be a StateCostOrigin"):
        DesiredStateIoRequest(
            "invalid-origin",
            1,
            0,
            DesiredStateOperation.SYNC_HARNESS_SESSION_REFS,
            cost_origin="ipc",  # type: ignore[arg-type]
        )


def test_completion_has_one_accepted_handoff_until_owner_releases_it(actor_host) -> None:
    class Store:
        def sync_harness_session_refs(self, refs):  # type: ignore[no-untyped-def]
            assert refs == {}
            return "stored"

        def load(self) -> DesiredState:
            return DesiredState()

    completions = []
    first = threading.Event()
    second = threading.Event()

    def complete(event):  # type: ignore[no-untyped-def]
        completions.append(event)
        (first if len(completions) == 1 else second).set()
        return AdmissionResult.ACCEPTED

    port = DesiredStateIoPort(
        Store(), complete=complete, capacity=1, retry_seconds=0.001,
        actor_host=actor_host,
    )
    request = DesiredStateIoRequest(
        "one-handoff",
        1,
        0,
        DesiredStateOperation.SYNC_HARNESS_SESSION_REFS,
        args=((),),
        context=("test",),
    )
    try:
        assert port.submit(request) is AdmissionResult.ACCEPTED
        assert first.wait(1.0)
        time.sleep(0.03)
        assert len(completions) == 1

        port.redeliver(request)
        assert second.wait(1.0)
        assert len(completions) == 2
        assert completions[0] == completions[1]
        assert port.acknowledge(request)
    finally:
        assert port.close(1.0)


def test_late_state_completion_is_joined_without_readmission(actor_host) -> None:
    class Store:
        calls = 0

        def sync_harness_session_refs(self, refs):  # type: ignore[no-untyped-def]
            assert refs == {}
            self.calls += 1
            raise StatePersistenceTimeout("state-correlation")

        def load(self) -> DesiredState:
            return DesiredState()

    store = Store()
    completions = []
    ready = threading.Event()
    polls = 0

    def late_result(correlation_id: str):  # type: ignore[no-untyped-def]
        nonlocal polls
        assert correlation_id == "state-correlation"
        polls += 1
        if polls == 1:
            return None
        return StateCommandCompleted(correlation_id, 1, "settled", None)

    def complete(event):  # type: ignore[no-untyped-def]
        completions.append(event)
        ready.set()
        return AdmissionResult.ACCEPTED

    port = DesiredStateIoPort(
        store,
        complete=complete,
        late_result=late_result,
        capacity=1,
        retry_seconds=0.001,
        actor_host=actor_host,
    )
    request = DesiredStateIoRequest(
        "operation",
        1,
        0,
        DesiredStateOperation.SYNC_HARNESS_SESSION_REFS,
        args=((),),
        context=("test",),
        cost_origin=StateCostOrigin.IPC,
    )
    try:
        assert port.submit(request) is AdmissionResult.ACCEPTED
        assert ready.wait(1.0)
        event = completions[-1]
        assert isinstance(event.result, DesiredStateIoCompleted)
        assert event.result.result == "settled"
        assert event.result.error_code is None
        assert store.calls == 1
        assert polls >= 2
        assert port.command_costs.snapshot()[
            "sync_harness_session_refs/ipc"
        ]["calls"] == 1
        assert port.acknowledge(request)
    finally:
        assert port.close(1.0)
