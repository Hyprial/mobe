# Decision record (#1833, O2a, lead ruling 2026-12-22):
# - A holder that answers ``busy`` is there and holds the space, so a join asks
#   it again after a short wait.  Several devices that join one new space at
#   the same moment, with one holder, are a normal case (PAC tasks).
# - Only busy holders are asked again, and only while no holder refused for
#   good.  The waits are random between zero and a limit that doubles, so that
#   devices which were refused together do not come back together.
# - Asking again ends ``JOIN_ROUND_TIMEOUT_SECONDS`` after the first busy
#   answer, so a slow holder asked before does not use up the time.  It also
#   ends when no caller waits for the join any more, and when the runtime
#   closes.  The join runs on one of the four workers of the directory
#   lifecycle, as before.
# - A device that does not hold the space, or cannot serve it now, answers
#   since O2a; it was silent before.  For a join both still mean "no holder",
#   which the org join repeats until its own limit.
"""Which holders a join asks, in which order, and when again."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
import random
import time

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

JOIN_ROUND_TIMEOUT_SECONDS = 10.0
BUSY_WAIT_SECONDS = 0.2
BUSY_WAIT_LIMIT_SECONDS = 1.0

_NO_HOLDER = frozenset({"no-holder-online", "unknown-space", "unavailable"})


def join_error_rank(error: OrgFsError) -> int:
    """V defect 4: how informative a failed holder's error is for the caller."""

    reason = error.details.get("reason") if isinstance(error.details, dict) else None
    if error.code == "no-holder-online":
        return 0
    if reason == "supplier-not-online":
        return 1
    if reason == "busy":
        return 2
    if error.code == "not-a-member":
        return 4
    return 3


def join_error_code(code: str) -> str:
    """The code a join reports for the refusal of one holder."""

    if code == "busy":
        return "unavailable"
    return "no-holder-online" if code in _NO_HOLDER else code


class HolderRounds:
    """Iterate over ``(holder, timeout)``; a holder noted as busy comes again."""

    def __init__(self, holders: Iterable[str], pause: Callable[[float], bool]) -> None:
        self._holders = list(holders)
        self._pause = pause
        self._deadline: float | None = None
        self._busy: list[str] = []
        self._final = False

    def failed(self, holder: str, error: OrgFsError) -> None:
        """Note why ``holder`` did not serve the join."""

        rank = join_error_rank(error)
        if rank == 2:
            self._busy.append(holder)
            if self._deadline is None:
                self._deadline = time.monotonic() + JOIN_ROUND_TIMEOUT_SECONDS
        self._final = self._final or rank > 2

    def __iter__(self) -> Iterator[tuple[str, float]]:
        for holder in self._holders:
            yield holder, JOIN_ROUND_TIMEOUT_SECONDS
        limit = BUSY_WAIT_SECONDS
        while self._busy and self._deadline is not None and not self._final:
            wait = random.uniform(0.0, limit)
            limit = min(2 * limit, BUSY_WAIT_LIMIT_SECONDS)
            if time.monotonic() + wait >= self._deadline or self._pause(wait):
                return
            again, self._busy = self._busy, []
            for holder in again:
                remaining = self._deadline - time.monotonic()
                if remaining <= 0:
                    return
                yield holder, remaining


__all__ = [
    "BUSY_WAIT_LIMIT_SECONDS",
    "BUSY_WAIT_SECONDS",
    "HolderRounds",
    "JOIN_ROUND_TIMEOUT_SECONDS",
    "join_error_code",
    "join_error_rank",
]
