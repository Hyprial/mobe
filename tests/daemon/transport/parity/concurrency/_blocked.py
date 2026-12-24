"""Support for the tests of one session doing several things at once.

Decision record (file header; no inline comments by repository rule):
- A blocked query is the instrument. The answering session declares a handler
  that reports it has started and then waits for the test to release it, so a
  test knows, by an event, that a query is inside its handler and can hold it
  there while it does something else on the asking session.
- Everything a test needs later is declared before the blocked query is sent,
  and each declaration is proved by an event: a handler that has answered, a
  subscription that has received. The authority's command pump lets a control
  command (declare, retire, reconfigure, close) wait for the running puts and
  queries before it, so a declare sent after the blocked query would wait for
  it on both implementations and the test would block itself.
- ``release`` is set in a ``finally`` by every user of a gate, so a failed
  assertion cannot leave a handler waiting: the authority closes a session only
  after its handlers returned. That ``finally`` waits for the parked calls but
  raises nothing (``Result.settle``): on the unfixed Rust transport the second
  of four parked queries never reaches its handler, and a wait that asserted
  in the ``finally`` reported its own time-out instead of that.
- A duration is compared with the query's own timeout, never with a fixed
  number of seconds: the claim under test is that an operation does not wait
  for the blocked query, and the query timeout is the time it would take if it
  did.
- A handler that must answer at once is proved by its answer, not by the
  return of the declare: a native Rust query returns at once with nothing
  until the declaration has reached the asking session.
"""

from __future__ import annotations

import threading
import time

from mobe.core.runtime.ports import KeySpace

from ..support import Collector, reach, unique_actor

BLOCKED_TIMEOUT = 20.0
"""Timeout of the blocked query: an operation that waits for it takes this long."""

WELL_BEFORE = 0.25
"""An operation is "well before the query timeout" below this fraction of it."""


def handler_key(tag: str) -> str:
    """A key of the ``feed-read`` family, allowed for ``query`` and for handlers."""

    keys = KeySpace()
    return f"{keys.prefix}/feed-read/{keys.encode_identity(unique_actor(tag))}"


class Gate:
    """A query handler that blocks every request until the test releases it.

    A readiness request (``payload == READY``) is answered at once and is not
    counted: it is how a test proves the declaration is served before it sends
    the query it wants to park, because a query sent before its declaration has
    reached the asking session never reaches the handler at all.

    ``entered`` is the number of parked requests inside the handler right now.
    ``wait_entered(n)`` is the event that proves ``n`` requests are blocked in
    their handlers at once.
    """

    READY = b"ready"

    def __init__(self, key: str) -> None:
        self.key = key
        self.release = threading.Event()
        self._condition = threading.Condition()
        self._entered = 0

    @property
    def entered(self) -> int:
        with self._condition:
            return self._entered

    def __call__(self, selector, payload):
        del selector
        if payload == self.READY:
            return [(self.key, self.READY)]
        with self._condition:
            self._entered += 1
            self._condition.notify_all()
        try:
            self.release.wait(BLOCKED_TIMEOUT + 30.0)
        finally:
            with self._condition:
                self._entered -= 1
                self._condition.notify_all()
        return [(self.key, b"late")]

    def wait_entered(self, count: int = 1, *, timeout: float = 10.0) -> None:
        with self._condition:
            assert self._condition.wait_for(lambda: self._entered >= count, timeout), (
                f"{count} request(s) never reached the handler of {self.key}: "
                f"{self._entered} did"
            )


class Result:
    """The outcome of a call made in a thread: its value, or the error it raised."""

    def __init__(self, call) -> None:
        self._call = call
        self.value: object = None
        self.error: BaseException | None = None
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            self.value = self._call()
        except BaseException as error:
            self.error = error
        finally:
            self._done.set()

    def start(self) -> None:
        self._thread.start()

    @property
    def done(self) -> bool:
        return self._done.is_set()

    def wait(self, timeout: float = BLOCKED_TIMEOUT + 5.0) -> None:
        """Wait for the call and re-raise its error, so a failure is not lost."""

        assert self._done.wait(timeout), "the call did not return in time"
        if self.error is not None:
            raise self.error

    def settle(self) -> bool:
        """Wait for the call to return and say whether it did; raise nothing.

        For a ``finally`` that releases a parked query. An assertion there
        would replace the exception already on its way out with its own, and a
        reader of the failure would see the clean-up's message instead of the
        test's. Nothing is lost by not raising here: every test asserts on the
        call's value after its ``finally``, and a call that never returned has
        none.
        """

        return self._done.wait(BLOCKED_TIMEOUT + 5.0)


class Blocked:
    """One key whose handler on ``peer`` blocks, asked from ``owner``.

    ``hold()`` sends one query in a thread and waits until it is inside its
    handler. Several calls in a row hold several queries there at once, one
    per call; ``release()`` lets them all finish.
    """

    def __init__(self, owner, peer, key: str) -> None:
        self.owner = owner
        self.key = key
        self.gate = Gate(key)
        self.registration = peer.declare_query_handler(key, self.gate)
        self.results: list[Result] = []

    def ask(self, payload: bytes = b""):
        errors: list[str] = []
        return self.owner.query(self.key, payload, errors=errors, timeout=BLOCKED_TIMEOUT), errors

    def hold(self, payload: bytes = b"") -> Result:
        """Prove the handler is served, then park one query in it."""

        self.prove_served()
        return self.send(payload)

    def prove_served(self) -> None:
        """Wait until the handler answers a readiness request for its key."""

        limit = time.monotonic() + 10.0
        while time.monotonic() < limit:
            samples, _ = self.ask(Gate.READY)
            if any(sample.payload == Gate.READY for sample in samples):
                return
            time.sleep(0.02)
        raise AssertionError(f"nothing served a readiness request for {self.key}")

    def send(self, payload: bytes = b"") -> Result:
        """Send one query in a thread and wait until it is inside its handler."""

        result = Result(lambda: self.ask(payload))
        self.results.append(result)
        result.start()
        self.gate.wait_entered(len(self.results))
        return result

    def release_and_join(self) -> None:
        """Let every held query finish and wait for each call to return; raise nothing.

        It is meant for a ``finally``: the failure that led there must be the
        one reported (``Result.settle``).
        """

        self.gate.release.set()
        for result in self.results:
            result.settle()


class Subscription:
    """A subscription of ``session`` on one actor's inbox, proved to receive."""

    def __init__(self, session, actor: str) -> None:
        self.keys = KeySpace()
        self.actor = actor
        self.seen = Collector()
        self.registration = session.subscribe(self.keys.inbox_all(actor), self.seen)

    def ready(self, publisher) -> None:
        reach(publisher, self.seen, self.keys, self.actor)

    def received(self, payload: bytes, *, timeout: float = 2.0) -> bool:
        return self.seen.wait_until(lambda seen: seen.holds(payload), timeout=timeout)


def answered(owner, key: str, answer: bytes, *, timeout: float = 10.0) -> None:
    """Wait until a query of ``owner`` for ``key`` is answered with ``answer``."""

    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        samples = owner.query(key, b"ready", timeout=1.0)
        if any(sample.payload == answer for sample in samples):
            return
        time.sleep(0.02)
    raise AssertionError(f"nothing answered a query for {key} with {answer!r}")


def seconds_since(began: float) -> float:
    return time.monotonic() - began


def assert_well_before_query_timeout(seconds: float, what: str) -> None:
    assert seconds < BLOCKED_TIMEOUT * WELL_BEFORE, (
        f"{what} took {seconds:.2f} s while a query was blocked: that is not well "
        f"before the query timeout of {BLOCKED_TIMEOUT:g} s"
    )
