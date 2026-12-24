"""A join has one deadline shared by membership, redial and OrgFS waits.

Inside it, waiting for a missing seat (``not-a-member`` / ``not-invited``) has
its own shorter limit, ``SEAT_WAIT_SECONDS``.  One limit covers every space of
the join and starts at the first such refusal.  A seat came within 7.9 s in ten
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
        """``maximum``, cut to what is left of the seat wait after ``not-invited``."""
        if not _not_invited(refusal):
            return maximum
        if self.seat_deadline is None:
            self.seat_deadline = self.clock() + SEAT_WAIT_SECONDS
        return max(0.0, min(maximum, self.seat_deadline - self.clock()))

    def answer(self, kept: RefusalT | None, error: RefusalT) -> RefusalT:
        """``kept`` while it is ``not-invited`` and its attempt is still cleaning up."""
        if kept is not None and _not_invited(kept) and error.details.get("cleanupRunning"):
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
