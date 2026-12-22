# Decision record (#1833, O2a, lead ruling 2026-12-22):
# - A holder that answers ``busy`` is there and holds the space, so a join asks
#   it again after a short wait.  Several devices that join one new space at
#   the same moment, with one holder, are a normal case (PAC tasks).
# - Only busy holders are asked again, and only while no holder refused for
#   good.  The waits are random between zero and a limit that doubles, so that
#   devices which were refused together do not come back together.
# - Asking ends ``JOIN_ROUND_TIMEOUT_SECONDS`` after the first busy answer,
#   for every holder after it, in the first round as well, so a slow holder
#   asked before does not use up the time.  No holder is asked once no caller
#   (the first or one that joined it) waits any more, or once the runtime
#   closes; each question gets the time that is left as its deadline, the
#   callers' own deadlines included.  A holder that refuses for good in a
#   later round ends the join at once.  The join runs on one of the four
#   workers of the directory lifecycle, as before.
# - Lead ruling r2 (2026-12-22), the commit point: after a holder's pages
#   have been taken in, the join is kept only if a caller still waits at that
#   moment.  A caller that left before it gets its timeout and the space is
#   discarded, on disk too.  A caller that leaves after it gets its timeout,
#   but the space stays joined and the next listing shows it.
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
    """Iterate over ``(holder, deadline)``; a holder noted as busy comes again.

    ``pause`` waits and answers whether to stop; ``callers`` answers until when
    a caller waits, or None when none waits any more.
    """

    def __init__(
        self,
        holders: Iterable[str],
        pause: Callable[[float], bool],
        callers: Callable[[], float | None] = lambda: float("inf"),
    ) -> None:
        self._holders = list(holders)
        self._pause = pause
        self._callers = callers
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

    def awaited(self) -> bool:
        """Whether a caller still waits: the commit point of a join."""

        until = self._callers()
        return until is not None and until > time.monotonic()

    def _until(self) -> float | None:
        callers = self._callers()
        if callers is None:
            return None
        now = time.monotonic()
        until = min(callers, now + JOIN_ROUND_TIMEOUT_SECONDS if self._deadline is None else self._deadline)
        return until if until > now else None

    def __iter__(self) -> Iterator[tuple[str, float]]:
        for holder in self._holders:
            until = self._until()
            if until is None:
                return
            yield holder, until
        limit = BUSY_WAIT_SECONDS
        while self._busy and self._deadline is not None and not self._final:
            wait = random.uniform(0.0, limit)
            limit = min(2 * limit, BUSY_WAIT_LIMIT_SECONDS)
            if time.monotonic() + wait >= self._deadline or self._pause(wait):
                return
            again, self._busy = self._busy, []
            for holder in again:
                until = self._until()
                if until is None or self._final:
                    return
                yield holder, until


__all__ = [
    "BUSY_WAIT_LIMIT_SECONDS",
    "BUSY_WAIT_SECONDS",
    "HolderRounds",
    "JOIN_ROUND_TIMEOUT_SECONDS",
    "join_error_code",
    "join_error_rank",
]
