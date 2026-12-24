"""Registration and reconfigure beside running queries (#2144), on both transports.

Decision record (file header; no inline comments by repository rule):
- ``test_query_control.py`` proves the three native methods without the
  authority, and tests/daemon/transport/session proves the authority on a
  scripted native. These tests hold what only the pair can show.
- That a reconfigure is waiting for local handlers is seen from outside: a
  query for a key of the same session is then answered or times out, and is
  never reported as empty.
- The dialing session is the one that reconfigures, with the endpoint it has,
  so it reaches the same peer again.
- What needs a fault inside the native library (an open that fails, a send
  that hangs) cannot be injected here for Rust; it is tested in
  tests/daemon/transport/reconfigure and in the crate.
"""

from __future__ import annotations

import threading
import time

import pytest

from mobe.core.edge.adapters.transport.transport import session_recovery
from mobe.core.runtime.ports import KeySpace

from ..concurrency._blocked import (
    BLOCKED_TIMEOUT,
    Blocked,
    Gate,
    Result,
    Subscription,
    answered,
    assert_well_before_query_timeout,
    handler_key,
)
from ..support import Collector, unique_actor, wait_until


class Draining:
    """The dialing session reconfigures while the peer's query is in its handler."""

    def __init__(self, linked) -> None:
        self.listener, self.dialer = linked.owner, linked.peer
        self.key, self.local = handler_key("held"), handler_key("local")
        self.entered, self.release = threading.Event(), threading.Event()
        self.effect = lambda: None
        self.dialer.declare_query_handler(self.local, lambda _selector, _payload: [(self.local, b"local")])
        self.dialer.declare_query_handler(self.key, self._hold)
        answered(self.dialer, self.local, b"local")
        answered(self.listener, self.key, Gate.READY)
        self.asked = Result(lambda: self.listener.query(self.key, b"", timeout=BLOCKED_TIMEOUT))
        self.rebuild = Result(lambda: self.dialer.reconfigure_connect((linked.endpoint,)))

    def _hold(self, _selector, payload):
        if payload == Gate.READY:
            return [(self.key, Gate.READY)]
        self.entered.set()
        self.release.wait(BLOCKED_TIMEOUT)
        self.effect()
        return [(self.key, b"late")]

    def start(self) -> None:
        self.asked.start()
        assert self.entered.wait(10), "the query never reached its handler"
        self.rebuild.start()
        limit = time.monotonic() + 4.0
        while time.monotonic() < limit:
            try:
                samples = self.dialer.query(self.local, b"", timeout=1.0)
            except TimeoutError as error:
                assert "being replaced during the query" in str(error)
                assert not self.rebuild.done, "the reconfigure did not wait for the handler"
                return
            assert [sample.payload for sample in samples] == [b"local"]
        raise AssertionError("the reconfigure never paused the local handlers")

    def finish(self) -> None:
        self.release.set()
        self.asked.settle()
        self.rebuild.settle()


def test_a_registration_begins_and_ends_while_a_query_of_the_session_is_blocked(linked) -> None:
    listener, dialer = linked.owner, linked.peer
    blocked = Blocked(dialer, listener, handler_key("blocked"))
    try:
        parked = blocked.hold()
        began = time.monotonic()
        dialer.subscribe(KeySpace().inbox_all(unique_actor("beside")), Collector()).close()
        seconds = time.monotonic() - began
        assert not parked.done
    finally:
        blocked.release_and_join()

    assert_well_before_query_timeout(seconds, "a registration and its end")
    samples, errors = parked.value
    assert ([sample.payload for sample in samples], errors) == ([b"late"], [])


def test_a_handler_can_send_and_answer_while_its_session_waits_for_it(linked) -> None:
    draining = Draining(linked)
    subscription = Subscription(draining.listener, unique_actor("effect"))
    subscription.ready(draining.dialer)
    draining.effect = lambda: draining.dialer.put(
        subscription.keys.inbox(subscription.actor, "effect"), b"effect"
    )
    try:
        draining.start()
    finally:
        draining.finish()

    draining.asked.wait()
    draining.rebuild.wait()
    assert [sample.payload for sample in draining.asked.value] == [b"late"]
    assert subscription.received(b"effect")
    answered(draining.dialer, draining.local, b"local")


@pytest.mark.parametrize("all_replies", [False, True])
def test_a_query_for_a_local_key_during_the_drain_times_out(linked, all_replies: bool) -> None:
    draining = Draining(linked)
    try:
        draining.start()
        with pytest.raises(TimeoutError, match="being replaced during the query"):
            draining.dialer.query(draining.local, b"", timeout=1.0, all_replies=all_replies)
        assert not draining.rebuild.done
    finally:
        draining.finish()

    draining.rebuild.wait()
    draining.asked.wait()
    assert [sample.payload for sample in draining.asked.value] == [b"late"]


def test_a_query_that_outlasts_the_waits_times_out_and_is_never_empty(linked, monkeypatch) -> None:
    monkeypatch.setattr(session_recovery, "ACCEPTED_TRAFFIC_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(session_recovery, "SEAL_SECONDS", 0.1)
    listener, dialer = linked.owner, linked.peer
    blocked = Blocked(dialer, listener, handler_key("blocked"))
    try:
        parked = blocked.hold()
        dialer.reconfigure_connect((linked.endpoint,))
        with pytest.raises(TimeoutError, match="session was replaced"):
            parked.wait()
    finally:
        blocked.release_and_join()

    blocked.prove_served()


def test_a_close_during_the_wait_for_a_handler_lets_it_finish_and_closes(linked) -> None:
    draining = Draining(linked)
    dialer = draining.dialer
    closing = Result(lambda: dialer.close(BLOCKED_TIMEOUT))
    try:
        draining.start()
        closing.start()
        assert wait_until(lambda: dialer.callback_pool_snapshot().closing)
        assert not closing.done
    finally:
        draining.finish()

    draining.rebuild.wait()
    closing.wait()
    assert dialer.session_health()["closed"] is True
    assert dialer.projection().closed is True
