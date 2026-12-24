# Policy around the mechanism port. It holds the rules that do not depend on
# how leftovers are found.
# - An incomplete identity never reaches the mechanism.
# - A failed end() is still followed by a second look: the processes may have
#   exited by themselves.
# - LeftoverChecks answers one question for a relaunch: has the check of the
#   previous launch finished. Whether ALIVE or UNKNOWN still allows a relaunch
#   is a product decision that the caller makes from the returned result.
# - An unexpected error leaves no result, so the relaunch stays blocked.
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


def clear_leftovers(
    identity: LaunchIdentity, mechanism: LeftoverMechanism, *, timeout: float,
) -> LeftoverResult:
    """Find, end and confirm within ``timeout`` seconds of mechanism waits."""
    if not identity.complete:
        return LeftoverResult(LeftoverState.UNKNOWN, detail="incomplete launch identity")
    deadline = time.monotonic() + timeout

    def remaining() -> float:
        return max(0.0, deadline - time.monotonic())

    try:
        found = mechanism.find(identity, timeout=remaining())
    except _PROBE_ERRORS as error:
        return LeftoverResult(LeftoverState.UNKNOWN, detail=str(error))
    if found is None:
        return LeftoverResult(LeftoverState.UNKNOWN, detail="leftovers cannot be determined")
    if not found:
        return LeftoverResult(LeftoverState.CLEAR)
    failure = None
    try:
        mechanism.end(found, timeout=remaining())
    except _PROBE_ERRORS as error:
        failure = str(error)
    try:
        alive = mechanism.find(identity, timeout=remaining())
    except _PROBE_ERRORS as error:
        return LeftoverResult(LeftoverState.UNKNOWN, found, str(error))
    if alive is None:
        return LeftoverResult(LeftoverState.UNKNOWN, found, failure or "end could not be confirmed")
    if alive:
        return LeftoverResult(LeftoverState.ALIVE, alive, failure)
    return LeftoverResult(LeftoverState.ENDED, found)


class LeftoverChecks:
    """Remember which launches have a finished check."""

    def __init__(self, mechanism: LeftoverMechanism) -> None:
        self._mechanism = mechanism
        self._lock = threading.Lock()
        self._running: dict[str, int] = {}
        self._results: dict[str, LeftoverResult] = {}

    def run(self, identity: LaunchIdentity, *, timeout: float) -> LeftoverResult:
        key = identity.launch_id
        if not key:
            return clear_leftovers(identity, self._mechanism, timeout=timeout)
        with self._lock:
            self._running[key] = self._running.get(key, 0) + 1
            self._results.pop(key, None)
        try:
            result = clear_leftovers(identity, self._mechanism, timeout=timeout)
            with self._lock:
                self._results[key] = result
            return result
        finally:
            with self._lock:
                self._running[key] -= 1
                if not self._running[key]:
                    del self._running[key]

    def finished_result(self, launch_id: str) -> LeftoverResult | None:
        """``None`` means no finished check: a relaunch must not start."""
        with self._lock:
            if launch_id in self._running:
                return None
            return self._results.get(launch_id)
