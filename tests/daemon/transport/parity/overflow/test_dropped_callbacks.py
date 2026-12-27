"""What the authority learns when its transport drops a callback (#891, #2268).

Decision record (file header; no inline comments by repository rule):
- The session under test is the real adapter of ``impl`` behind the real
  ``TransportSessionAuthority``, opened as the daemon opens it. Nothing is
  faked and no method is added to a test double: the claim under test is that
  the adapter reports what its native side dropped, so a double would measure
  the double.
- The drop is produced by the transport itself, not by a parked callback. A
  parked user callback blocks a worker of the authority, downstream of the
  native hand-off lane, and never fills that lane (measured: 43 samples
  published to a parked subscription, none dropped on either transport). What
  fills it is a burst: a publisher publishing faster than the lane drains.
  Both transports read the lane capacity from ``MOBE_ZENOH_CALLBACK_QUEUE_CAPACITY``
  before the session is built, so a small value keeps the burst short.
- The burst is published by a raw adapter of the same implementation, without
  an authority in front of it. Through an authority every put is an actor
  command, which paces the burst: measured, it took 2 to 3 bursts of 200 on
  python, 5 on rust, and in 1 of 3 runs 12 bursts dropped nothing at all.
  In front of the authority the drop is a race between the burst and what
  the authority does per sample, so the burst is sized with headroom on both
  sides: 400 samples dropped at least 81 on python and 196 on rust in 6 of 6
  measured runs each, where 100 dropped as few as 2. The subscriber side,
  which is what the tests are about, keeps its authority.
- The authority has a second, own way to lose a sample: when its callback
  pool is full it refuses the sample itself and counts it as rejected without
  any native drop. The burst is 400 samples, below that pool's limit of 512
  per registration, so the pool cannot be the one that refused: a reported
  drop can only have come from the native count, which is the method under
  test. The test asserts the bound.
- A query overload is produced by parking the four query workers and sending
  one more query than the queue holds. A dropped query comes back at once
  with no reply and no error; a queued one waits. The Python transport counts
  dropped queries apart from dropped subscriber callbacks, and the Rust
  transport must do the same, or every query overload looks to the authority
  like lost inbox data and starts a recovery. The count is also read on the
  adapter itself, without the authority in between.
- ``NativeTransport`` is the contract between the authority and an adapter
  (design doc, section 2.4: every method of the 1.2 table). A runtime check
  of both real adapters fails while one lacks a method.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

from mobe.core.runtime.ports import KeySpace, NativeTransport

from ..conftest import open_native, open_session
from ..support import Collector, free_endpoint, reach, unique_actor, wait_until

CALLBACK_CAPACITY = 2
QUERY_CAPACITY = 1
BURST = 400
POOL_LIMIT_PER_REGISTRATION = 512
RECOVERY_SECONDS = 30.0
PARKED_HANDLERS = 4
EXTRA_QUERIES = 6
QUERY_TIMEOUT = 2.0
DROPPED_BEFORE = QUERY_TIMEOUT / 2
NO_REACTION_SECONDS = 2.0


def burst(publisher, key: str) -> None:
    for index in range(BURST):
        publisher.put(key, b"dropped %d" % index)


def test_a_dropped_subscriber_callback_is_reported_and_then_recovered(
    monkeypatch, impl: str
) -> None:
    assert BURST < POOL_LIMIT_PER_REGISTRATION, (
        "the burst could fill the authority's callback pool; the test would no longer "
        "tell a native drop from a refusal by the authority"
    )
    monkeypatch.setenv("MOBE_ZENOH_CALLBACK_QUEUE_CAPACITY", str(CALLBACK_CAPACITY))

    endpoint = free_endpoint()
    subscriber = open_session(impl, listen=(endpoint,))
    publisher = open_native(impl, connect=(endpoint,))
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    registration = subscriber.subscribe(keys.inbox_all(actor), seen)
    try:
        reach(publisher, seen, keys, actor)

        burst(publisher, keys.inbox(actor, "burst"))
        assert wait_until(
            lambda: subscriber.projection().rejected > 0, timeout=10.0
        ), "the authority never reported a dropped callback"
        projection = subscriber.projection()
        assert projection.callbacks_complete is False

        generation = projection.generation
        assert wait_until(
            lambda: subscriber.projection().callbacks_complete, timeout=RECOVERY_SECONDS
        ), "the authority did not complete a recovery after the drop"
        assert subscriber.projection().generation > generation, "no recovery was run"
    finally:
        registration.close()
        publisher.close()
        subscriber.close()


class ParkedCallback(Collector):
    """A collector that holds every sample from ``hold`` on, until released.

    Until the hold sample arrives it behaves like any ``Collector``, so
    ``reach`` can prove the subscription. From then on its callback waits,
    and the samples behind it wait in the subscription's hand-off lane. The
    wait is bounded so a failed test cannot leave a lane thread parked.
    """

    HOLD = b"hold"

    def __init__(self) -> None:
        super().__init__()
        self.holding = threading.Event()
        self._release = threading.Event()
        self._gate = threading.Event()

    def __call__(self, sample) -> None:
        if sample.payload == self.HOLD:
            self._gate.set()
        if self._gate.is_set():
            self.holding.set()
            self._release.wait(60)
        super().__call__(sample)

    def release(self) -> None:
        self._release.set()


def test_the_adapter_reports_the_native_drop_count(monkeypatch, impl: str) -> None:
    """The method the authority reads, on the adapter itself.

    The callback is parked, so the lane fills by construction: with room for
    two samples, the third sample after the parked one is dropped. The count
    is exactly one, and it was zero before.
    """

    monkeypatch.setenv("MOBE_ZENOH_CALLBACK_QUEUE_CAPACITY", str(CALLBACK_CAPACITY))

    endpoint = free_endpoint()
    native = open_native(impl, listen=(endpoint,))
    publisher = open_native(impl, connect=(endpoint,))
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = ParkedCallback()
    registration = native.subscribe(keys.inbox_all(actor), seen, generation=1)
    try:
        assert native.callback_overflow_count() == 0
        reach(publisher, seen, keys, actor)
        key = keys.inbox(actor, "park")
        publisher.put(key, ParkedCallback.HOLD)
        assert seen.holding.wait(10), "the callback never parked"
        for index in range(CALLBACK_CAPACITY + 1):
            publisher.put(key, b"queued %d" % index)
        assert wait_until(
            lambda: native.callback_overflow_count() == 1, timeout=10.0
        ), "the adapter did not report exactly one dropped callback"
        seen.release()
    finally:
        seen.release()
        registration.close()
        publisher.close()
        native.close()


class ParkedHandler:
    """A query handler that answers the ready probe and parks everything else."""

    READY = b"ready"
    PARK = b"park"

    def __init__(self, key: str) -> None:
        self.key = key
        self.parked = 0
        self._release = threading.Event()
        self._lock = threading.Lock()

    def __call__(self, selector, payload):
        del selector
        if payload == self.READY:
            return [(self.key, self.READY)]
        with self._lock:
            self.parked += 1
        self._release.wait(120)
        return [(self.key, b"late")]

    def release(self) -> None:
        self._release.set()


@contextmanager
def overloaded_server(impl: str, open_side):
    """A server whose query queue has dropped at least one query.

    ``open_side`` builds each session: the authority's ``open_session`` or
    ``open_native``, so the same overload can be observed with and without
    the authority in front of the server. The four query workers are parked
    by four sessions, one query each, because one session has at most four
    queries in flight. With the queue holding one query, the sixth request in
    is dropped. Every parked handler is released and every session closed on
    exit. Yields the server, after the drop.
    """

    through_authority = open_side is open_session
    declare = {}
    if not through_authority:
        declare["generation"] = 1
    endpoint = free_endpoint()
    server = open_side(impl, listen=(endpoint,))
    try:
        keys = KeySpace()
        key = f"{keys.prefix}/feed-read/{unique_actor('device')}"
        handler = ParkedHandler(key)
        declared = server.declare_query_handler(key, handler, **declare)
        try:
            holders = [open_side(impl, connect=(endpoint,)) for _ in range(PARKED_HANDLERS)]
            try:
                askers = [open_side(impl, connect=(endpoint,)) for _ in range(EXTRA_QUERIES)]
                try:
                    parked = _overload(key, handler, holders, askers)
                    try:
                        yield server
                    finally:
                        handler.release()
                        for thread in parked:
                            thread.join(30)
                finally:
                    for session in askers:
                        session.close()
            finally:
                for session in holders:
                    session.close()
        finally:
            declared.close()
    finally:
        server.close()


def _overload(key: str, handler: ParkedHandler, holders, askers) -> list[threading.Thread]:
    for session in [*holders, *askers]:
        assert wait_until(
            lambda session=session: bool(session.query(key, ParkedHandler.READY, timeout=1.0)),
            timeout=10.0,
        ), "the handler never answered the ready probe"
    parked = []
    for session in holders:
        thread = threading.Thread(
            target=session.query, args=(key, ParkedHandler.PARK), kwargs={"timeout": 60.0}
        )
        thread.start()
        parked.append(thread)
    assert wait_until(lambda: handler.parked >= PARKED_HANDLERS, timeout=10.0), (
        "the query workers were never parked"
    )

    waited = []
    for session in askers:
        started = time.monotonic()
        session.query(key, ParkedHandler.PARK, timeout=QUERY_TIMEOUT)
        waited.append(time.monotonic() - started)
    assert any(seconds < DROPPED_BEFORE for seconds in waited), (
        "no query came back at once; no query was dropped"
    )
    return parked


def test_a_dropped_query_does_not_mark_subscriber_callbacks_incomplete(
    monkeypatch, impl: str
) -> None:
    monkeypatch.setenv("MOBE_ZENOH_QUERY_QUEUE_CAPACITY", str(QUERY_CAPACITY))

    with overloaded_server(impl, open_session) as server:
        assert not wait_until(
            lambda: server.projection().rejected > 0, timeout=NO_REACTION_SECONDS
        ), "a dropped query was counted as a dropped callback"
        assert server.projection().callbacks_complete is True, (
            "a dropped query marked subscriber callbacks incomplete"
        )


def test_the_adapter_counts_no_dropped_callback_after_a_query_overload(monkeypatch, impl: str):
    """The count the authority reads, on the adapter itself, after a query overload.

    Read without the authority in between, so the claim does not depend on
    when the authority looks.
    """

    monkeypatch.setenv("MOBE_ZENOH_QUERY_QUEUE_CAPACITY", str(QUERY_CAPACITY))

    with overloaded_server(impl, open_native) as server:
        assert server.callback_overflow_count() == 0


def test_both_real_adapters_pass_the_native_transport_port_check(impl: str) -> None:
    native = open_native(impl)
    try:
        members = NativeTransport.__protocol_attrs__
        missing = sorted(name for name in members if not hasattr(native, name))
        assert isinstance(native, NativeTransport), (
            f"{type(native).__name__} lacks: {missing}"
        )
    finally:
        native.close()
