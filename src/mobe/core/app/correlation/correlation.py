"""Bounded, generation-fenced completion routing at system edges.

Actor-domain command admission is deliberately not represented here.  A caller
registers a one-shot waiter before submitting a typed command and the domain's
event sink publishes the eventual completion.  Exact generation/version
matching is optional for callers which cannot know a child actor generation in
advance; those callers must use a globally unique correlation id.

``any_version`` leaves the version out: a harness actor adds one for each
message it handles, so its version does not say which attempt an event is for.

``event_sink`` hears of a refused event once per operation and reason: the first
field that did not match, or ``no_waiter``.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from typing import Generic, Protocol, TypeVar, cast


class CompletionReceipt(StrEnum):
    """Receipt for a completion, not for mailbox admission."""

    COMMITTED = "committed"
    OVERLOADED = "overloaded"
    STALE = "stale"
    CLOSING = "closing"


class CorrelatedEvent(Protocol):
    correlation_id: str
    generation: int
    version: int


EventT = TypeVar("EventT", bound=CorrelatedEvent)


@dataclass(frozen=True, slots=True)
class CorrelationKey:
    correlation_id: str
    attempt_token: str
    generation: int
    versions: frozenset[int]

    def mismatch(self, event: CorrelatedEvent, attempt_token: str, any_version: bool) -> str:
        if attempt_token != self.attempt_token:
            return "token"
        if event.generation != self.generation:
            return "generation"
        return "" if any_version or event.version in self.versions else "version"


class CorrelationRouterClosed(RuntimeError):
    pass


class CorrelationRouterOverloaded(RuntimeError):
    pass


class CorrelationWaiter(Generic[EventT]):
    def __init__(self, router: CorrelationEventRouter, key: CorrelationKey) -> None:
        self._router = router
        self.key = key
        self._ready = threading.Event()
        self._event: EventT | None = None
        self._cancelled = False
        self._lock = threading.Lock()

    def _commit(self, event: CorrelatedEvent) -> bool:
        with self._lock:
            if self._cancelled or self._ready.is_set():
                return False
            self._event = cast(EventT, event)
            self._ready.set()
            return True

    def wait(self, timeout: float) -> EventT:
        if timeout < 0:
            raise ValueError("timeout must not be negative")
        if not self._ready.wait(timeout):
            self.cancel()
            raise TimeoutError(
                f"completion deadline elapsed for {self.key.correlation_id}"
            )
        return cast(EventT, self._event)

    def cancel(self) -> None:
        with self._lock:
            if self._ready.is_set() or self._cancelled:
                return
            self._cancelled = True
        self._router._cancel(self.key, self)


class CorrelationEventRouter:
    """Thread-safe bounded registry for one-shot completion waiters."""

    def __init__(self, *, capacity: int = 256, event_sink: Callable[..., None] | None = None) -> None:
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self._capacity = capacity
        self._event_sink = event_sink
        self._reported: deque[tuple[str, str]] = deque(maxlen=256)
        self._lock = threading.Lock()
        self._waiters: dict[CorrelationKey, CorrelationWaiter[CorrelatedEvent]] = {}
        self._closed = False

    def register(
        self,
        correlation_id: str,
        *,
        attempt_token: str,
        generation: int,
        versions: frozenset[int],
    ) -> CorrelationWaiter[CorrelatedEvent]:
        correlation_id = correlation_id.strip()
        if not correlation_id:
            raise ValueError("correlation_id must not be blank")
        attempt_token = attempt_token.strip()
        if not attempt_token:
            raise ValueError("attempt_token must not be blank")
        if generation < 0:
            raise ValueError("generation must not be negative")
        if not versions or any(version < 0 for version in versions):
            raise ValueError("versions must contain non-negative values")
        key = CorrelationKey(correlation_id, attempt_token, generation, versions)
        waiter: CorrelationWaiter[CorrelatedEvent] = CorrelationWaiter(self, key)
        with self._lock:
            if self._closed:
                raise CorrelationRouterClosed("correlation router is closing")
            if len(self._waiters) >= self._capacity:
                raise CorrelationRouterOverloaded("correlation router is full")
            if any(item.correlation_id == correlation_id for item in self._waiters):
                raise ValueError(f"correlation already registered: {correlation_id}")
            self._waiters[key] = waiter
        return waiter

    def publish(
        self,
        event: CorrelatedEvent,
        *,
        attempt_token: str | None = None,
        any_version: bool = False,
    ) -> CompletionReceipt:
        """Commit an exact completion to one waiter.

        A late or generation/version-mismatched event is explicitly stale.  It
        can never wake a later operation reusing the same human-readable id.
        """

        if not all(
            hasattr(event, field)
            for field in ("correlation_id", "generation", "version")
        ):
            raise TypeError("completion must carry correlation/generation/version")
        if getattr(event, "admission", None) is not None:
            # Actor ports may publish typed diagnostics for OVERLOADED/CLOSING
            # admission.  They are explicitly not mutation completions.
            return CompletionReceipt.STALE
        event_attempt = attempt_token
        if event_attempt is None:
            event_attempt = str(getattr(event, "attempt_token", ""))
            if not event_attempt and event.correlation_id.startswith("lifecycle:"):
                event_attempt = event.correlation_id.removeprefix("lifecycle:")
            if not event_attempt:
                return CompletionReceipt.STALE
        with self._lock:
            if self._closed:
                return CompletionReceipt.CLOSING
            key = next(
                (item for item in self._waiters if item.correlation_id == event.correlation_id),
                None,
            )
            reason = key.mismatch(event, event_attempt, any_version) if key else "no_waiter"
            waiter = None if key is None or reason else self._waiters.pop(key)
        if waiter is not None and waiter._commit(event):
            return CompletionReceipt.COMMITTED
        self._report_refused(event, event_attempt, reason or "no_waiter")
        return CompletionReceipt.STALE

    def _report_refused(self, event: CorrelatedEvent, attempt: str, reason: str) -> None:
        refusal = (event.correlation_id.rsplit(":", 2)[0], reason)
        with self._lock:
            if self._event_sink is None or refusal in self._reported:
                return
            self._reported.append(refusal)
        with suppress(Exception):
            self._event_sink(
                "completion_refused", correlationId=event.correlation_id, attempt=attempt,
                eventType=type(event).__name__, reason=reason, version=event.version,
            )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            waiters = tuple(self._waiters.values())
            self._waiters.clear()
        for waiter in waiters:
            waiter.cancel()

    def pending(self) -> int:
        with self._lock:
            return len(self._waiters)

    def _cancel(
        self,
        key: CorrelationKey,
        waiter: CorrelationWaiter[CorrelatedEvent],
    ) -> None:
        with self._lock:
            if self._waiters.get(key) is waiter:
                del self._waiters[key]
