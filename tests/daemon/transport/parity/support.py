"""Shared helpers of the transport parity suite (not fixtures).

Decision record (file header; no inline comments by repository rule):
- Every key is built with KeySpace, so each operation uses a key family that
  contract/transport-wire/families.json allows for it. The Rust transport
  rejects keys outside those families; a test with a hand-written key would
  measure the key allowlist, not transport behaviour.
- Waiting is event-driven: a Collector blocks on a threading.Condition, and a
  declaration is made observable by a query round trip instead of a sleep.
- A subscription is in effect on the publishing session only once the link
  has carried its declaration there, and that moment differs per
  subscription. Measured through the authority on both transports: one of two
  subscriptions on one key received while the other, declared just before it,
  did not; and a sample reached a second subscription after a probe sent
  later had already been counted on the first. No test therefore uses one
  subscription as a readiness probe for another, and no test asserts on the
  first publish after a subscribe. A test calls ``reach`` / ``reach_all``,
  which publish numbered probes until every subscription it asserts on holds
  the same number, and starts its assertions from the emptied collectors.
- A loopback port is taken from a probe socket bound to port 0 because zenoh
  does not report the port of a ``:0`` listener.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable

from mobe.core.runtime.ports import KeySpace, TransportSample

IMPLEMENTATIONS = ("python", "rust")
WAIT_SECONDS = 8.0
REACH = "reach"
PROBES = 200
PROBE_WAIT = 0.1
SILENCE = 0.5


def free_endpoint() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return f"tcp/127.0.0.1:{probe.getsockname()[1]}"


class Collector:
    """A subscriber callback that lets a test wait for samples to arrive.

    ``wait_for(n)`` returns True once ``n`` samples have been recorded in
    total. It counts from the record, not from a flag, so a test can wait for
    the first sample and then for the second without a reset in between.
    """

    def __init__(self) -> None:
        self.items: list[TransportSample] = []
        self._condition = threading.Condition()

    def __call__(self, sample: TransportSample) -> None:
        with self._condition:
            self.items.append(sample)
            self._condition.notify_all()

    def wait(self, timeout: float = WAIT_SECONDS) -> bool:
        return self.wait_for(1, timeout)

    def wait_for(self, count: int, timeout: float = WAIT_SECONDS) -> bool:
        deadline = time.monotonic() + timeout
        with self._condition:
            while len(self.items) < count:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    def wait_until(
        self, holds: Callable[["Collector"], bool], *, timeout: float = WAIT_SECONDS
    ) -> bool:
        """Wait until ``holds(self)`` is true; the callback runs under the lock."""

        deadline = time.monotonic() + timeout
        with self._condition:
            while not holds(self):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    def reset(self) -> None:
        with self._condition:
            self.items.clear()

    def payloads(self) -> list[bytes]:
        with self._condition:
            return [sample.payload for sample in self.items]

    def holds(self, payload: bytes) -> bool:
        with self._condition:
            return any(sample.payload == payload for sample in self.items)


def wait_until(check: Callable[[], bool], *, timeout: float = WAIT_SECONDS) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return False


def unique_actor(prefix: str) -> str:
    return f"{prefix}.{time.time_ns():x}"


def _probe(index: int) -> bytes:
    return b"probe" + index.to_bytes(4, "big")


def _probe_delivered(seen: Collector, index: int) -> bool:
    marker = _probe(index)
    return seen.wait_until(lambda collector: collector.holds(marker), timeout=PROBE_WAIT)


def drain(publisher, keys: KeySpace, actor: str, *seen: Collector) -> list[TransportSample]:
    """Wait until one numbered probe has reached every subscription in ``seen``.

    Probes go to ``inbox(actor, REACH)`` with rising numbers and stop at the
    first number every collector holds. Deliveries to one subscription keep
    publish order (the order test asserts it), so once a collector holds
    probe ``n`` everything published before it has reached that collector
    too. When every collector holds the same probe, nothing published before
    it is on its way to any of them.

    Every collector is emptied and the samples that carried the last probe
    are returned in the order of ``seen``. Raises when a bounded number of
    probes went unanswered.
    """

    for index in range(PROBES):
        publisher.put(keys.inbox(actor, REACH), _probe(index))
        if all(_probe_delivered(collector, index) for collector in seen):
            arrived = [
                next(sample for sample in collector.items if sample.payload == _probe(index))
                for collector in seen
            ]
            for collector in seen:
                collector.reset()
            return arrived
    raise AssertionError(f"no probe reached the subscriptions in {PROBES} publishes")


def reach(publisher, seen: Collector, keys: KeySpace, actor: str) -> TransportSample:
    """Wait until ``seen``, a subscription on the other session, receives.

    Returns the sample that proved it; ``seen`` is empty afterwards.
    """

    return drain(publisher, keys, actor, seen)[0]


def reach_all(publisher, keys: KeySpace, actor: str, *seen: Collector) -> list[TransportSample]:
    """``reach`` for several subscriptions, all matching ``inbox(actor, REACH)``."""

    return drain(publisher, keys, actor, *seen)


def still_receives(
    publisher, seen: Collector, keys: KeySpace, actor: str, *, probes: int = PROBES
) -> TransportSample | None:
    """Prove by delivery that ``seen`` receives now, for instance after a rebuild.

    Same probes as ``drain``. Returns the sample that carried the first probe
    the collector held and empties the collector, or None when ``probes``
    went unanswered. A caller that asserts the negative passes a small
    ``probes``: the positive case ends at the first answer, the negative one
    waits the whole bound, so it is a bounded wait and is named as such where
    it is used.
    """

    for index in range(probes):
        publisher.put(keys.inbox(actor, REACH), _probe(index))
        if _probe_delivered(seen, index):
            arrived = next(sample for sample in seen.items if sample.payload == _probe(index))
            seen.reset()
            return arrived
    return None


__all__ = [
    "IMPLEMENTATIONS",
    "KeySpace",
    "PROBES",
    "REACH",
    "SILENCE",
    "WAIT_SECONDS",
    "Collector",
    "drain",
    "free_endpoint",
    "reach",
    "reach_all",
    "still_receives",
    "unique_actor",
    "wait_until",
]
