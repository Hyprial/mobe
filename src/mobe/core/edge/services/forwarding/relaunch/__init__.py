# Decision notes (offline start, #2766):
# - A sidecar that cannot fetch the relay list because the network is absent is
#   not broken. Such a failure is never booked against the restart budget; it is
#   tried again after 5, 10, 20, 40 and then every 60 seconds until it succeeds.
# - A login page that is not passed yet and a wrong clock make the list server's
#   certificate fail. That wait is the same, but its cause is told apart, because
#   the user can act on it. A change of cause does not restart the count.
# - The sidecar alone decides which failures those are and says so with the
#   RELAY_MAP_UNREACHABLE and RELAY_MAP_UNTRUSTED codes. A start that merely
#   times out here is still an ordinary failure: a sidecar that is really stuck
#   looks the same.
# - The wait names the host of the list server, because a mistyped address cannot be
#   told from a missing network. The sidecar reports the host on its own; it is
#   never cut out of an error text.
# - A booked failure ends the wait, so the state names the latest cause.
"""Failure accounting and relaunch delays of the forwarding sidecar."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mobe.kernel import SupervisionPolicy, capped_exponential

from ..policy import ForwardingSidecarError

NETWORK_WAITS = {"RELAY_MAP_UNREACHABLE": "waiting", "RELAY_MAP_UNTRUSTED": "untrusted"}
WAITING_NETWORK = "waiting-network"
NETWORK_WAIT_FIRST_SECONDS = 5.0
NETWORK_WAIT_LONGEST_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class NetworkWait:
    """Why the relay list is out of reach, and the host it was asked from."""

    cause: str
    host: str


def network_wait_of(error: BaseException) -> NetworkWait | None:
    """The wait the sidecar asked for, or None for a real failure."""

    cause = NETWORK_WAITS.get(error.code) if isinstance(error, ForwardingSidecarError) else None
    return NetworkWait(cause, str(error.details.get("relayMapHost") or "")) if cause else None


def close_quietly(*owners: Any) -> None:
    """Close every owner of a child that never got installed; the first cause stays the error."""

    for owner in owners:
        try:
            if owner is not None:
                owner.close()
        except Exception:  # noqa: BLE001
            pass


class RelaunchLedger:
    """Booked failures in the policy window, and network waits beside them.

    Not synchronized: the supervisor's lock or its state actor owns the instance.
    """

    def __init__(self, policy: SupervisionPolicy, jitter_source: Callable[[], float]) -> None:
        self._policy = policy
        self._jitter_source = jitter_source
        self._failures: deque[float] = deque()
        self._waits = 0
        self._wait: NetworkWait | None = None

    @property
    def network_wait(self) -> NetworkWait | None:
        """The latest wait while waiting for a network, else None."""

        return self._wait if self._waits else None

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

    def wait(self, wait: NetworkWait) -> tuple[bool, float]:
        """Note one more try without a network; return whether it says something new, and the delay."""

        news = wait != self.network_wait
        self._waits += 1
        self._wait = wait
        return news, capped_exponential(
            NETWORK_WAIT_FIRST_SECONDS, NETWORK_WAIT_LONGEST_SECONDS, self._waits - 1
        )

    def installed(self) -> int:
        """A child runs: end the wait and return how many tries it took."""

        waits, self._waits = self._waits, 0
        return waits
