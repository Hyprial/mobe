"""A join has one deadline shared by membership, redial and OrgFS waits.

Inside it, waiting for a missing seat (``not-a-member`` / ``not-invited``) has
its own shorter limit, ``SEAT_WAIT_SECONDS``.  One limit covers every space of
the join and starts at the first such refusal; from then on every OrgFS attempt
and wait of the join ends within it, whatever the later answer is.  A seat came within 7.9 s in ten
real rejoins on one machine; real networks are slower, and a refusal that comes
too early costs the user a new invitation and a new data directory.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol, TypeVar

from mobe.kernel import MEMBERSHIP_BUDGETS, ipc_errors

SEAT_WAIT_SECONDS = 30.0


class Refusal(Protocol):
    """A storage refusal, read only through its details."""

    details: Mapping[str, Any]


RefusalT = TypeVar("RefusalT", bound=Refusal)


def _not_invited(refusal: Refusal | None) -> bool:
    return refusal is not None and refusal.details.get("reason") == "not-invited"


class JoinBudget:
    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self.clock = clock or time.monotonic
        self.seconds = MEMBERSHIP_BUDGETS["join"].seconds
        self.started = self.clock()
        self.deadline = self.started + self.seconds
        self.seat_deadline: float | None = None

    def seat_wait(self, refusal: Refusal | None, maximum: float) -> float:
        """``maximum``, cut to what is left of the seat wait once it has started."""
        if self.seat_deadline is None:
            if not _not_invited(refusal):
                return maximum
            self.seat_deadline = self.clock() + SEAT_WAIT_SECONDS
        return max(0.0, min(maximum, self.seat_deadline - self.clock()))

    def seat_spent(self) -> bool:
        return self.seat_deadline is not None and self.clock() >= self.seat_deadline

    def seat_timeout(self, leg: str) -> dict[str, Any]:
        """Details of the lifecycle wait timeout, for an attempt with no time left."""
        return {"message": "OrgFS lifecycle wait timed out", "leg": leg, "budgetSeconds": SEAT_WAIT_SECONDS}

    def kept_refusal(self, unready: RefusalT | None, seat: RefusalT | None) -> RefusalT | None:
        """The refusal to report when the join budget ends, rather than its timeout.

        ``unready`` is an unreadable roster or a holder that is not ready yet.
        """
        return unready or (seat if _not_invited(seat) else None)

    @staticmethod
    def refusal_to_report(kept: RefusalT | None, error: RefusalT) -> RefusalT:
        """``kept`` while it says more than ``error``.

        That is ``not-invited`` while its attempt is still cleaning up,
        ``not-invited`` or an unreadable roster over a holder that is not ready,
        and any kept error over a question that was cut: a cut is no answer.
        """
        if kept is None:
            return error
        if _not_invited(kept) and error.details.get("cleanupRunning"):
            return kept
        reason = error.details.get("reason")
        if reason == "sync-interrupted":
            return kept
        if reason == "holder-not-ready" and (_not_invited(kept) or kept.details.get("reason") == "roster-unavailable"):
            return kept
        return error

    def remaining(self, leg: str, maximum: float | None = None) -> float:
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            self.expired(leg)
        return remaining if maximum is None else min(maximum, remaining)

    def expired(self, leg: str) -> None:
        from ..service import OrgNetworkError

        raise OrgNetworkError(
            ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
            f"Org join leg {leg} exhausted the {self.seconds:g}s join budget.",
            {"operation": "join", "leg": leg, "budgetSeconds": self.seconds},
        )
