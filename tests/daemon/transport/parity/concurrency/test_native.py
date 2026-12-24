"""The native transports, without the authority, while one outgoing query is blocked.

Decision record (file header; no inline comments by repository rule):
- This is the one deliberate exception to the suite's rule that every session
  is opened through ``TransportSessionAuthority``. The authority's command
  pump makes a control command (declare, retire, reconfigure, close) wait for
  the running puts and queries before it, on both implementations, so through
  the authority these operations would wait for the blocked query by design
  and the claim under test could not be observed. That waiting is the
  authority's documented ordering, not a defect; no test here asserts it as
  wanted behaviour. The transports are still built by
  ``build_native_transport``, which is the only constructor the daemon uses.
- The claim under test: a query that waits for its replies must not hold up
  the session's other operations. Before the fix the Rust transport kept one
  lock from sending a query until its last reply, so a declare, a
  reconfiguration and a close queued behind a query parked in a handler.
- The native Python transport is the reference, measured through these
  fixtures before the assertions were written: during a blocked query a
  declare returns at once and the query goes on to its own timeout, which it
  reports as the error name ``Timeout``; a close and a reconfiguration return
  well before that timeout and end the query with no samples and no error
  names.
- A reconfiguration is compared with the query timeout only, not with a
  duration: the Python one takes about half a second for its own rebuild
  (parity-rulings.md, ruling 7).
- Every registration handle is kept for the life of the test. On the native
  Rust transport a declaration ends when its handle is garbage-collected,
  while native Python keeps it (ruling 6: accepted on this layer; through the
  authority the product contract is tested in ``test_authority.py``). A handle
  dropped here would end the declaration and the test would measure nothing.
- A blocked query is released in a ``finally`` and joined before either
  session is closed, so no handler is left waiting on a session being closed.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace

import pytest

from mobe.core.edge.adapters.transport.transport.native.selection import build_native_transport

from mobe.core.runtime.ports import KeySpace

from ..conftest import _default_config
from ..support import Collector, free_endpoint, reach, unique_actor
from ._blocked import BLOCKED_TIMEOUT, Result, assert_well_before_query_timeout, handler_key


class NativePair:
    """Two native sessions of one implementation, connected only to each other.

    ``keep`` holds every declaration handle a test obtains on either session
    for the life of the pair, so no test has to remember to.
    """

    def __init__(self, impl: str) -> None:
        self.impl = impl
        self.endpoint = free_endpoint()
        self._handles: list[object] = []
        config = _default_config()
        self.owner = build_native_transport(
            replace(config, listen=(self.endpoint,), connect=()), implementation=impl
        )
        try:
            self.peer = build_native_transport(
                replace(config, listen=(), connect=(self.endpoint,)), implementation=impl
            )
        except BaseException:
            self.owner.close()
            raise
        expected = "RustTransport" if impl == "rust" else "PythonTransport"
        if type(self.owner).__name__ != expected or self.owner.implementation != impl:
            self.close()
            pytest.fail(f"a {impl} session was requested and did not come out as one")

    def close(self) -> None:
        self.peer.close()
        self.owner.close()

    def keep(self, handle):
        """Hold a declaration handle until the pair is closed, and return it."""

        self._handles.append(handle)
        return handle


def _forget(sample) -> None:
    """The callback of a subscription that exists only to be declared."""

    del sample


@pytest.fixture
def native(impl: str):
    pair = NativePair(impl)
    try:
        yield pair
    finally:
        pair.close()


class Parked:
    """One query of ``owner`` parked in a handler of ``peer``; its handle is kept.

    The handler answers a readiness request at once and parks every other
    request until ``release``. So the declaration is proved to be served before
    the query under test is sent: a native query sent before its declaration
    has reached the asking session waits out its whole timeout with nothing.
    """

    READY = b"ready"

    def __init__(self, pair: NativePair, key: str) -> None:
        self.pair = pair
        self.key = key
        self.errors: list[str] = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.handle = pair.keep(pair.peer.declare_query_handler(key, self._handler, generation=1))
        self.result = Result(self._ask)

    def _handler(self, selector, payload) -> list[tuple[str, bytes]]:
        del selector
        if payload == self.READY:
            return [(self.key, self.READY)]
        self.started.set()
        self.release.wait(BLOCKED_TIMEOUT + 30.0)
        return [(self.key, b"late")]

    def _ask(self) -> list:
        return self.pair.owner.query(
            self.key, b"blocked", errors=self.errors, timeout=BLOCKED_TIMEOUT
        )

    def prove_served(self) -> None:
        """Wait until the peer answers a readiness request for the parked key."""

        limit = time.monotonic() + 10.0
        while time.monotonic() < limit:
            if any(sample.payload == self.READY for sample in self.pair.owner.query(self.key, self.READY, timeout=1.0)):
                return
            time.sleep(0.02)
        raise AssertionError(f"nothing served a readiness request for {self.key}")

    def hold(self) -> None:
        """Prove the declaration is served, then send the query and wait until it is parked."""

        self.prove_served()
        self.send()

    def send(self) -> None:
        """Send the query in a thread and wait until it is inside its handler.

        A test that parks several queries proves every declaration first and
        calls this for each: once one query holds the session, a readiness
        request sent for the next would wait behind it on a transport that
        serves one query at a time, and the test would report the wrong cause.
        """

        self.result.start()
        assert self.started.wait(10), "the query never reached the handler"


def test_a_declaration_during_a_blocked_query_does_not_wait_for_it(native) -> None:
    parked = Parked(native, handler_key("blocked"))
    try:
        parked.hold()
        began = time.monotonic()
        native.keep(native.owner.subscribe("mobe/v1/inbox/native-probe/**", _forget, generation=1))
        seconds = time.monotonic() - began
        assert_well_before_query_timeout(seconds, "a declaration")
        assert not parked.result.done, "the declaration ended the blocked query"
    finally:
        parked.release.set()
        parked.result.settle()

    assert [(s.key, s.payload) for s in parked.result.value] == [(parked.key, b"late")], (
        "the declaration must leave the blocked query alive to receive its answer"
    )
    assert parked.errors == []


def test_close_during_a_blocked_query_returns_at_once_and_ends_the_query(native) -> None:
    parked = Parked(native, handler_key("blocked"))
    try:
        parked.hold()
        began = time.monotonic()
        native.owner.close()
        seconds = time.monotonic() - began
    finally:
        parked.release.set()
        parked.result.settle()

    assert_well_before_query_timeout(seconds, "close")
    assert parked.result.value == []
    assert parked.errors == [], "close ended the blocked query with an error name"


def test_close_during_a_blocked_query_respects_the_deadline_it_is_given(native) -> None:
    parked = Parked(native, handler_key("blocked"))
    try:
        parked.hold()
        began = time.monotonic()
        native.owner.close(1.0)
        seconds = time.monotonic() - began
    finally:
        parked.release.set()
        parked.result.settle()

    assert seconds < 2.0, f"close(1.0) took {seconds:.2f} s, more than its own deadline"
    assert parked.result.value == []
    assert parked.errors == []


def test_reconfigure_during_a_blocked_query_does_not_wait_and_ends_the_query(native) -> None:
    parked = Parked(native, handler_key("blocked"))
    try:
        parked.hold()
        began = time.monotonic()
        native.owner.reconfigure_connect((native.endpoint,))
        seconds = time.monotonic() - began
    finally:
        parked.release.set()
        parked.result.settle()

    assert_well_before_query_timeout(seconds, "a reconfiguration")
    assert parked.result.value == []
    assert parked.errors == [], "a reconfiguration ended the blocked query with an error name"


def test_a_put_is_delivered_while_four_queries_are_blocked_at_once(native) -> None:
    parked = [Parked(native, handler_key(f"blocked-{index}")) for index in range(4)]
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    native.keep(native.peer.subscribe(keys.inbox_all(actor), seen, generation=1))
    try:
        for one in parked:
            one.prove_served()
        reach(native.owner, seen, keys, actor)
        for one in parked:
            one.send()
        began = time.monotonic()
        native.owner.put(keys.inbox(actor, "during"), b"during")
        delivered = seen.wait_until(lambda collector: collector.holds(b"during"), timeout=BLOCKED_TIMEOUT / 5)
        seconds = time.monotonic() - began
    finally:
        for one in parked:
            one.release.set()
        for one in parked:
            one.result.settle()

    assert_well_before_query_timeout(seconds, "a put")
    assert delivered, "the put was not delivered while four queries were blocked"
    for one in parked:
        assert [(s.key, s.payload) for s in one.result.value] == [(one.key, b"late")]
        assert one.errors == []
