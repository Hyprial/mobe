"""An idle status refresh owner parks its workers and never wakes on a timer (#1657).

The checks read what each refresh thread waits on instead of measuring time, so
a loaded machine cannot change the result.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

import pytest

from mobe.core.app.application.messaging.status.refresh import (
    CoalescedRefreshAuthority,
)

_WATCHDOG_SECONDS = 30.0
_WORKERS = 4


class _Waits:
    """Every condition wait a refresh thread starts, with its timeout."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._by_thread: dict[str, list[float | None]] = {}

    def record(self, thread: str, timeout: float | None) -> None:
        with self._changed:
            self._by_thread.setdefault(thread, []).append(timeout)
            self._changed.notify_all()

    def when_all_wait(self, count: int) -> dict[str, list[float | None]]:
        with self._changed:
            assert self._changed.wait_for(
                lambda: len(self._by_thread) >= count, _WATCHDOG_SECONDS
            )
            return {name: list(waits) for name, waits in self._by_thread.items()}


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Waits]:
    observed = _Waits()
    original = threading.Condition.wait

    def wait(self: threading.Condition, timeout: float | None = None) -> bool:
        name = threading.current_thread().name
        if name.startswith("status-refresh-"):
            observed.record(name, timeout)
        return original(self, timeout)

    monkeypatch.setattr(threading.Condition, "wait", wait)
    yield observed


def _refresh_threads() -> list[threading.Thread]:
    return [
        thread
        for thread in threading.enumerate()
        if thread.name.startswith("status-refresh-")
    ]


def test_idle_workers_wait_without_a_timeout(waits: _Waits, actor_host: Any) -> None:
    authority = CoalescedRefreshAuthority(actor_host=actor_host, workers=_WORKERS)
    sampled = threading.Event()
    try:
        authority.request("endpoint", sampled.set)
        assert sampled.wait(_WATCHDOG_SECONDS)
        observed = waits.when_all_wait(_WORKERS)
        assert {timeout for timeouts in observed.values() for timeout in timeouts} == {
            None
        }
    finally:
        assert authority.close(_WATCHDOG_SECONDS)


def test_workers_start_on_first_request_and_end_with_close(actor_host: Any) -> None:
    before = len(_refresh_threads())
    authority = CoalescedRefreshAuthority(actor_host=actor_host, workers=_WORKERS)
    assert len(_refresh_threads()) == before
    authority.request("endpoint", lambda: None)
    assert len(_refresh_threads()) == before + _WORKERS
    assert authority.close(_WATCHDOG_SECONDS)
    assert len(_refresh_threads()) == before


def test_unused_owner_closes_without_starting_a_worker(actor_host: Any) -> None:
    before = len(_refresh_threads())
    authority = CoalescedRefreshAuthority(actor_host=actor_host)
    assert authority.close(0.0)
    assert not authority.request("endpoint", lambda: None).accepted
    assert len(_refresh_threads()) == before


def test_capacity_counts_waiting_work_beside_the_running_one(actor_host: Any) -> None:
    authority = CoalescedRefreshAuthority(actor_host=actor_host, capacity=2, workers=1)
    entered, release = threading.Event(), threading.Event()
    sampled: list[str] = []

    def hold() -> None:
        entered.set()
        assert release.wait(_WATCHDOG_SECONDS)
        sampled.append("running")

    try:
        assert authority.request("running", hold).accepted
        assert entered.wait(_WATCHDOG_SECONDS)
        assert authority.request("first", lambda: sampled.append("first")).accepted
        assert authority.request("second", lambda: sampled.append("second")).accepted
        refused = authority.request("third", lambda: sampled.append("third"))
        assert (refused.accepted, refused.queued) == (False, False)
        assert authority.status("third")["refreshQueued"] is False
        assert not authority.close(0.0)
    finally:
        release.set()
        assert authority.close(_WATCHDOG_SECONDS)
    assert sampled == ["running", "first", "second"]


def test_a_failing_sample_leaves_the_worker_serving(actor_host: Any) -> None:
    authority = CoalescedRefreshAuthority(actor_host=actor_host, workers=1)

    def fail() -> None:
        raise SystemExit("probe stopped")

    failed = authority.request("bad", fail)
    served = threading.Event()
    authority.request("good", served.set)
    assert served.wait(_WATCHDOG_SECONDS)
    assert authority.close(_WATCHDOG_SECONDS)
    status = authority.status("bad", operation_id=failed.operation_id)
    assert status["refreshState"] == "failed"
    assert status["lastError"] == "SystemExit: probe stopped"
