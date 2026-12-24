# Decision notes (offline start, #2766):
# - A sidecar that cannot fetch the relay list because the network is absent is
#   not broken. Such a failure is never booked against the restart budget; it is
#   tried again after 5, 10, 20, 40 and then every 60 seconds until it succeeds.
# - The sidecar alone decides which failures those are and says so with the
#   RELAY_MAP_UNREACHABLE code. A start that merely times out here is still an
#   ordinary failure: a sidecar that is really stuck looks the same.
# - A booked failure ends the wait, so the state names the latest cause.
"""Failure accounting and relaunch delays of the forwarding sidecar."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from mobe.kernel import SupervisionPolicy, capped_exponential

from ..policy import ForwardingSidecarError

RELAY_MAP_UNREACHABLE = "RELAY_MAP_UNREACHABLE"
WAITING_NETWORK = "waiting-network"
NETWORK_WAIT_FIRST_SECONDS = 5.0
NETWORK_WAIT_LONGEST_SECONDS = 60.0


def waits_for_network(error: BaseException) -> bool:
    """Whether the sidecar reported that the relay list is out of reach."""

    return isinstance(error, ForwardingSidecarError) and error.code == RELAY_MAP_UNREACHABLE


class RelaunchLedger:
    """Booked failures in the policy window, and network waits beside them.

    Not synchronized: the supervisor's lock or its state actor owns the instance.
    """

    def __init__(self, policy: SupervisionPolicy, jitter_source: Callable[[], float]) -> None:
        self._policy = policy
        self._jitter_source = jitter_source
        self._failures: deque[float] = deque()
        self._waits = 0

    @property
    def failures(self) -> int:
        return len(self._failures)

    @property
    def exhausted(self) -> bool:
        return len(self._failures) > self._policy.max_restarts

    @property
    def down_state(self) -> str:
        """The visible state while no child is installed."""

        if self._waits:
            return WAITING_NETWORK
        return "failed" if self.exhausted else "restarting"

    def book(self) -> tuple[int, float | None]:
        """Book one failure; the delay is None once the budget is spent."""

        self._waits = 0
        now = time.monotonic()
        self._failures.append(now)
        while self._failures and now - self._failures[0] > self._policy.restart_window:
            self._failures.popleft()
        count = len(self._failures)
        return count, None if self.exhausted else self._policy.delay(count, self._jitter_source())

    def wait(self) -> tuple[int, float]:
        """Note one more try without a network; return its number and the delay."""

        self._waits += 1
        return self._waits, capped_exponential(
            NETWORK_WAIT_FIRST_SECONDS, NETWORK_WAIT_LONGEST_SECONDS, self._waits - 1
        )

    def installed(self) -> int:
        """A child runs: end the wait and return how many tries it took."""

        waits, self._waits = self._waits, 0
        return waits
