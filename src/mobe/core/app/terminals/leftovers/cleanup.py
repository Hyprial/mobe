# Policy around the mechanism port. It holds the rules that do not depend on
# how leftovers are found.
# - An incomplete identity never reaches the mechanism.
# - A failed end() is still followed by a second look: the processes may have
#   exited by themselves.
# - A time limit that is not above zero gives UNKNOWN without any call.
# - What find() returns is copied to a tuple and checked; anything else is a
#   programming error and raises.
# - LeftoverChecks answers one question for a relaunch: has the check of the
#   previous launch finished. Whether ALIVE or UNKNOWN still allows a relaunch
#   is a product decision that the caller makes from the returned result.
# - One check runs per launch at a time, so the newest run is the only one that
#   can store a result. It drops the earlier result when it starts, and an
#   unexpected error therefore leaves none and the relaunch stays blocked.
# - A caller that never got its turn stores nothing and drops nothing.
# - There is no real mechanism yet. UndecidedMechanism raises on first use.
"""End what a finished terminal left running, and confirm it."""

from __future__ import annotations

import threading
import time

from mobe.kernel import ProcessLivenessProbeError

from .contracts import LaunchIdentity
from .contracts import LeftoverMechanism
from .contracts import LeftoverProcess
from .contracts import LeftoverResult
from .contracts import LeftoverState
from .contracts import is_identity_text

_PROBE_ERRORS = (OSError, ProcessLivenessProbeError)


class LeftoverMechanismUndecided(NotImplementedError):
    """Step 0 has not decided how to find leftover processes safely."""


class UndecidedMechanism:
    """Placeholder until step 0 names a mechanism for each platform."""

    def find(self, identity: LaunchIdentity, *, timeout: float) -> tuple[LeftoverProcess, ...] | None:
        raise LeftoverMechanismUndecided(
            "no mechanism to find leftover processes yet: hc-only step 0 is open (issue 2462)"
        )

    def end(self, processes: tuple[LeftoverProcess, ...], *, timeout: float) -> None:
        raise LeftoverMechanismUndecided(
            "no mechanism to end leftover processes yet: hc-only step 0 is open (issue 2462)"
        )


def _reason(error: BaseException) -> str:
    return str(error) or type(error).__name__


def _look(
    mechanism: LeftoverMechanism, identity: LaunchIdentity, timeout: float,
) -> tuple[LeftoverProcess, ...] | None:
    found = mechanism.find(identity, timeout=timeout)
    if found is None:
        return None
    processes = tuple(found)
    if not all(isinstance(process, LeftoverProcess) for process in processes):
        raise TypeError("find() must return LeftoverProcess values or None")
    return processes


def clear_leftovers(
    identity: LaunchIdentity, mechanism: LeftoverMechanism, *, timeout: float,
) -> LeftoverResult:
    """Find, end and confirm within ``timeout`` seconds of mechanism waits."""
    if not identity.complete:
        return LeftoverResult(LeftoverState.UNKNOWN, detail="incomplete launch identity")
    if not timeout > 0:
        return LeftoverResult(LeftoverState.UNKNOWN, detail="no time to check")
    deadline = time.monotonic() + timeout

    def remaining() -> float:
        return max(0.0, deadline - time.monotonic())

    try:
        found = _look(mechanism, identity, remaining())
    except _PROBE_ERRORS as error:
        return LeftoverResult(LeftoverState.UNKNOWN, detail=_reason(error))
    if found is None:
        return LeftoverResult(LeftoverState.UNKNOWN, detail="leftovers cannot be determined")
    if not found:
        return LeftoverResult(LeftoverState.CLEAR)
    failure = None
    try:
        mechanism.end(found, timeout=remaining())
    except _PROBE_ERRORS as error:
        failure = _reason(error)

    def unconfirmed(reason: str) -> LeftoverResult:
        detail = "; ".join(part for part in (failure, reason) if part)
        return LeftoverResult(LeftoverState.UNKNOWN, found, detail)

    try:
        alive = _look(mechanism, identity, remaining())
    except _PROBE_ERRORS as error:
        return unconfirmed(_reason(error))
    if alive is None:
        return unconfirmed("end could not be confirmed")
    if alive:
        return LeftoverResult(LeftoverState.ALIVE, alive, failure)
    return LeftoverResult(LeftoverState.ENDED, found)


class LeftoverChecks:
    """Run one check per launch at a time and remember what it found."""

    def __init__(self, mechanism: LeftoverMechanism) -> None:
        self._mechanism = mechanism
        self._condition = threading.Condition()
        self._callers: dict[str, int] = {}
        self._busy: set[str] = set()
        self._results: dict[str, LeftoverResult] = {}

    def run(self, identity: LaunchIdentity, *, timeout: float) -> LeftoverResult:
        """Wait for any check of the same launch, within ``timeout``, then check."""
        key = identity.launch_id
        if not is_identity_text(key) or not timeout > 0:
            return clear_leftovers(identity, self._mechanism, timeout=timeout)
        deadline = time.monotonic() + timeout
        with self._condition:
            self._callers[key] = self._callers.get(key, 0) + 1
        try:
            return self._run_in_turn(key, identity, deadline)
        finally:
            with self._condition:
                self._callers[key] -= 1
                if not self._callers[key]:
                    del self._callers[key]

    def _run_in_turn(self, key: str, identity: LaunchIdentity, deadline: float) -> LeftoverResult:
        limit = min(max(0.0, deadline - time.monotonic()), threading.TIMEOUT_MAX)
        with self._condition:
            free = self._condition.wait_for(lambda: key not in self._busy, limit)
            left = deadline - time.monotonic()
            if not free or left <= 0:
                return LeftoverResult(LeftoverState.UNKNOWN, detail="no turn to check this launch within the time limit")
            self._busy.add(key)
            self._results.pop(key, None)
        try:
            result = clear_leftovers(identity, self._mechanism, timeout=left)
            with self._condition:
                self._results[key] = result
            return result
        finally:
            with self._condition:
                self._busy.discard(key)
                self._condition.notify_all()

    def finished_result(self, launch_id: str) -> LeftoverResult | None:
        """``None`` means no finished check: a relaunch must not start."""
        with self._condition:
            if launch_id in self._callers:
                return None
            return self._results.get(launch_id)
