from __future__ import annotations
import threading
import time
from dataclasses import dataclass
from mobe.core.domain.messaging.inbox.contracts.api  import (
    SubmissionResult,
)
from mobe.core.domain.messaging.inbox.contracts.ports  import (
    SubmissionProjection,
)

from ..events import (
    CompletionReceiptClaim,
    CompletionReceiptState,
    DispatchIoRequested,
)


class _CompletionReceipts:
    """Bounded actor-processed receipts; mailbox admission is not settlement."""

    def __init__(self, capacity: int) -> None:
        self._capacity = capacity
        self._condition = threading.Condition()
        self._states: dict[str, CompletionReceiptState] = {}
        self._generations: dict[str, int] = {}
        self._observed: dict[str, None] = {}
        self._kept: set[str] = set()

    def claim(self, token: str, generation: int) -> CompletionReceiptClaim:
        with self._condition:
            state = self._states.get(token)
            if state is CompletionReceiptState.RETRY:
                self._states[token] = CompletionReceiptState.PENDING
                self._generations[token] = generation
                return CompletionReceiptClaim.NEW
            if state is CompletionReceiptState.PENDING:
                if self._generations[token] != generation:
                    self._generations[token] = generation
                    return CompletionReceiptClaim.NEW
                return CompletionReceiptClaim.WAIT
            if state is CompletionReceiptState.SETTLED:
                self._observed[token] = None
                return CompletionReceiptClaim.SETTLED
            if len(self._states) >= self._capacity:
                oldest = next(iter(self._observed), None)
                if oldest is None:
                    return CompletionReceiptClaim.FULL
                del self._observed[oldest]
                self._states.pop(oldest, None)
                self._generations.pop(oldest, None)
            self._states[token] = CompletionReceiptState.PENDING
            self._generations[token] = generation
            return CompletionReceiptClaim.NEW

    def acknowledge(
        self, token: str, state: CompletionReceiptState, *, generation: int | None = None, observed: bool = False,
    ) -> None:
        with self._condition:
            if token not in self._states:
                return
            if state is CompletionReceiptState.RETRY and (
                self._states[token] is not CompletionReceiptState.PENDING or self._generations[token] != generation
            ):
                return
            self._states[token] = state
            if state is CompletionReceiptState.SETTLED:
                self._kept.discard(token)
            if observed:
                self._observed[token] = None
            self._condition.notify_all()

    def wait(self, token: str, timeout: float) -> CompletionReceiptState | None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            while self._states.get(token) is CompletionReceiptState.PENDING:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)
            state = self._states.get(token)
            if state is CompletionReceiptState.SETTLED:
                self._observed[token] = None
            return state

    def can_reassociate(self, token: str) -> bool:
        with self._condition:
            return self._states.get(token) in (CompletionReceiptState.PENDING, CompletionReceiptState.RETRY)

    def keep(self, token: str) -> bool:
        """Mark a result the actor's mailbox has taken; the mark ends when it settles.

        Only a settled token is ever evicted, so no mark outlives its token.
        """

        with self._condition:
            if self._states.get(token) is not CompletionReceiptState.PENDING:
                return False
            self._kept.add(token)
            return True

    def is_kept(self, token: str) -> bool:
        with self._condition:
            return token in self._kept

    def is_settled(self, token: str) -> bool:
        with self._condition:
            return self._states.get(token) is CompletionReceiptState.SETTLED


_NOTICE_LOG_EVENTS = {
    "expiry_notice": "inbox.expired_sender_notice",
    "link_unknown_notice": "inbox.link_unknown_notice",
}
_REASSOCIATED_KINDS = frozenset(
    {"submit", "progress", "alarm", "explicit_alarm", *_NOTICE_LOG_EVENTS}
)


@dataclass(frozen=True, slots=True)
class _PendingDispatch:
    request: DispatchIoRequested
    completion_kind: str
    pre_results: tuple[SubmissionResult, ...] = ()
    # At most one timestamp per message already owned by this dispatch. A wake
    # must survive the older I/O result that can otherwise reintroduce backoff.
    online_wakes: tuple[tuple[str, int], ...] = ()
    reassociated: bool = False
@dataclass(frozen=True, slots=True)
class _DurableSubmissionReceipt:
    command_digest: str
    result: SubmissionProjection
class _SubmissionReceiptConflict(RuntimeError):
    pass
class _DurableCompletionHandoffs:
    """Bounded cross-thread notices backed by already-persisted outbox rows."""

    def __init__(self, capacity: int, receipts: _CompletionReceipts) -> None:
        self._capacity = capacity
        self._receipts = receipts
        self._lock = threading.Lock()
        self._claims: set[tuple[str, str]] = set()

    def record(self, correlation_id: str, receipt_token: str) -> bool:
        """Expose durable handoff to the actor only after settling its receipt."""

        claim = (correlation_id, receipt_token)
        with self._lock:
            if claim not in self._claims and len(self._claims) >= self._capacity:
                return False
            self._receipts.acknowledge(receipt_token, CompletionReceiptState.SETTLED, observed=True)
            self._claims.add(claim)
            return True

    def consume_all(self) -> tuple[tuple[str, str], ...]:
        with self._lock:
            claims = tuple(self._claims)
            self._claims.clear()
            return claims
