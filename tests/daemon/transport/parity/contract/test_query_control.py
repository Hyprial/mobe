"""validate_endpoints, drain_queries and resume_queries of the native transports.

Decision record (file header; no inline comments by repository rule):
- ``TransportSessionAuthority`` calls these three around a reconfiguration
  (#2144). The tests call the object of ``build_native_transport`` directly,
  because the authority resumes at the end of every reconfiguration and would
  hide what the transport itself keeps paused.
- ``WITH_QUERY_CONTROL`` names the implementations that have the methods. The
  expected values are those of the Python transport; the pull request that
  completes the pair adds "python" here and nothing else in this file.
- One listening session asks its own handlers. A query to a local handler needs
  no link, so an empty answer means a refusal and never a link still opening.
- Handlers are parked on events. That a drain has begun is seen from outside: a
  second key that was answered is no longer answered. The only elapsed time used
  as proof is the 5-second drain budget itself.
- The refusal is reported by ``zenoh.queryable.overflow``. The Python transport
  logs it, the Rust one sends it to the event sink, so a test reads both places.
- The pause of a drain and the pause of a rebuild are independent. Both orders
  are here; a rebuild is held open by a handler that is still running. A
  ``drain_queries`` that starts inside a rebuild cannot run out of time before
  that rebuild does, because both have the same 5 seconds. That order, and the
  reopen of a closed session, are tested on the owner in
  crates/mobe-transport/src/query/tests/control.rs, where the rebuild can be
  held at will.
- A drain that ``close`` interrupts is not timed here: Python lets it end with the
  last handler or its own budget, Rust ends it at once with the timeout. The Rust
  rule is tested on the owner, in the same file as above.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace

import pytest

from mobe.core.edge.adapters.transport.transport.native.selection import build_native_transport
from mobe.core.runtime.ports import KeySpace

from ..concurrency._blocked import Result, handler_key
from ..conftest import _default_config
from ..support import WAIT_SECONDS, Collector, free_endpoint, unique_actor, wait_until

WITH_QUERY_CONTROL = ("python", "rust")
DRAIN_ERROR = "native query effects did not drain before rebuild"
CUT_SHORT = 4.0
"""Clearly less than the 5 seconds a drain may take."""

OVERFLOW = "zenoh.queryable.overflow"


class Controlled:
    """One native session with a handler that answers and one that parks."""

    def __init__(self, impl: str, caplog: pytest.LogCaptureFixture) -> None:
        self._caplog = caplog
        self._events: list[str] = []
        self.native = build_native_transport(
            replace(_default_config(), listen=(free_endpoint(),), connect=()),
            implementation=impl,
            event_sink=lambda name, fields: self._events.append(name),
        )
        self.ready_key = handler_key("ready")
        self.parked_key = handler_key("parked")
        self.answers = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.on_release = lambda: None
        self.asked: list[Result] = []
        try:
            self._handles = [
                self.native.declare_query_handler(self.ready_key, self._ready, generation=1),
                self.native.declare_query_handler(self.parked_key, self._parked, generation=1),
            ]
        except BaseException:
            self.native.close()
            raise

    def _ready(self, selector, payload):
        del selector, payload
        self.answers += 1
        return [(self.ready_key, b"ready")]

    def _parked(self, selector, payload):
        del selector, payload
        self.entered.set()
        self.release.wait(60)
        self.on_release()
        return [(self.parked_key, b"late")]

    def answered(self, timeout: float = WAIT_SECONDS) -> bool:
        samples = self.native.query(self.ready_key, b"", timeout=timeout)
        return [sample.payload for sample in samples] == [b"ready"]

    def wait_refused(self) -> None:
        """Wait until a query is refused; one that ran out of time proves nothing."""

        limit = time.monotonic() + WAIT_SECONDS
        while (left := limit - time.monotonic()) > 0:
            if not self.answered(left) and time.monotonic() < limit:
                return
            time.sleep(0.01)
        raise AssertionError("queries were still accepted")

    def park(self) -> Result:
        """Send one query in a thread and wait until it is inside its handler."""

        result = Result(lambda: self.native.query(self.parked_key, b"", timeout=30.0))
        self.asked.append(result)
        result.start()
        assert self.entered.wait(10), "the query never reached its handler"
        return result

    def drain_in_background(self) -> Result:
        """Start a drain and wait until new queries are refused."""

        draining = Result(self.native.drain_queries)
        draining.start()
        self.wait_refused()
        return draining

    def overflow_reports(self) -> int:
        logged = [getattr(record, "event", None) for record in self._caplog.records]
        return (self._events + logged).count(OVERFLOW)

    def generation(self) -> int:
        return self.native.session_health()["generation"]

    def finish(self) -> None:
        self.release.set()
        for result in self.asked:
            result.settle()
        self.native.close()


@pytest.fixture(params=WITH_QUERY_CONTROL)
def controlled(request: pytest.FixtureRequest, caplog: pytest.LogCaptureFixture):
    session = Controlled(request.param, caplog)
    try:
        yield session
    finally:
        session.finish()


@pytest.mark.parametrize("endpoint", ["nonsense", "tcp/127.0.0.1", "tcp/:7447", "tcp/127.0.0.1:port"])
def test_a_connect_set_that_cannot_open_is_refused_and_changes_nothing(controlled, endpoint: str) -> None:
    native = controlled.native
    config, generation = native.config, controlled.generation()

    with pytest.raises(ValueError, match="not a zenoh endpoint"):
        native.validate_endpoints(("tcp/127.0.0.1:7447", endpoint))

    assert native.config == config
    assert controlled.generation() == generation
    assert controlled.answered()


def test_a_valid_connect_set_is_accepted_and_not_adopted(controlled) -> None:
    native = controlled.native
    config, generation = native.config, controlled.generation()

    assert native.validate_endpoints(("tcp/127.0.0.1:7447",)) is None
    assert native.validate_endpoints(()) is None

    assert native.config == config
    assert controlled.generation() == generation
    assert controlled.answered()


def test_a_drained_transport_refuses_new_queries_until_it_is_resumed(controlled) -> None:
    native = controlled.native
    assert controlled.answered()
    assert controlled.overflow_reports() == 0

    assert native.drain_queries() is None
    assert not controlled.answered()
    assert not controlled.answered()
    assert controlled.answers == 1, "a refused query reached its handler"
    assert wait_until(lambda: controlled.overflow_reports() > 0)
    assert controlled.overflow_reports() == 1, "one report stands for the first hundred refusals of a key"

    assert native.resume_queries() is None
    assert controlled.answered()


def test_a_drain_waits_for_the_running_handler_which_can_still_put_and_reply(controlled) -> None:
    native, keys, actor = controlled.native, KeySpace(), unique_actor("drain")
    seen = Collector()
    subscription = native.subscribe(keys.inbox_all(actor), seen, generation=1)
    controlled.on_release = lambda: native.put(keys.inbox(actor, "effect"), b"effect")
    parked = controlled.park()
    draining = controlled.drain_in_background()
    assert not draining.done, "the drain ended while a handler was running"

    controlled.release.set()
    draining.wait()
    parked.wait()

    assert [sample.payload for sample in parked.value] == [b"late"]
    assert seen.wait() and seen.payloads() == [b"effect"]
    assert not controlled.answered(), "a finished drain must stay paused"
    native.resume_queries()
    assert controlled.answered()
    subscription.close()


def test_a_drain_out_of_time_raises_and_stays_paused(controlled) -> None:
    native = controlled.native
    parked = controlled.park()

    with pytest.raises(TimeoutError, match=DRAIN_ERROR):
        native.drain_queries()

    assert not controlled.answered()
    controlled.release.set()
    parked.wait()
    assert [sample.payload for sample in parked.value] == [b"late"]
    assert not controlled.answered()
    native.resume_queries()
    assert controlled.answered()


def test_the_pause_outlives_a_reconfiguration(controlled) -> None:
    native, generation = controlled.native, controlled.generation()
    native.drain_queries()

    native.reconfigure_connect(())

    assert controlled.generation() == generation + 1
    assert not controlled.answered()
    native.resume_queries()
    assert controlled.answered()


def test_a_resume_during_a_reconfiguration_does_not_lift_its_pause(controlled) -> None:
    native, generation = controlled.native, controlled.generation()
    parked = controlled.park()
    rebuilding = Result(lambda: native.reconfigure_connect(()))
    rebuilding.start()
    controlled.wait_refused()

    native.resume_queries()
    assert not controlled.answered(), "resume_queries lifted the pause of the reconfiguration"
    assert not rebuilding.done, "the reconfiguration ended before its pause was checked"

    controlled.release.set()
    parked.wait()
    rebuilding.wait()
    assert controlled.generation() == generation + 1
    assert controlled.answered()


def test_a_reconfiguration_that_cannot_drain_keeps_session_and_pause(controlled) -> None:
    native, generation = controlled.native, controlled.generation()
    parked = controlled.park()
    with pytest.raises(TimeoutError, match=DRAIN_ERROR):
        native.drain_queries()

    with pytest.raises(TimeoutError, match=DRAIN_ERROR):
        native.reconfigure_connect(())

    assert controlled.generation() == generation
    assert not controlled.answered()
    native.resume_queries()
    assert controlled.answered()
    controlled.release.set()
    parked.wait()
    assert [sample.payload for sample in parked.value] == [b"late"]


def test_a_reconfiguration_drains_by_itself_and_reopens_the_queries(controlled) -> None:
    native, generation = controlled.native, controlled.generation()
    parked = controlled.park()

    with pytest.raises(TimeoutError, match=DRAIN_ERROR):
        native.reconfigure_connect(())
    assert controlled.generation() == generation
    assert controlled.answered()

    controlled.release.set()
    parked.wait()
    native.reconfigure_connect(())
    assert controlled.generation() == generation + 1
    assert controlled.answered()


def test_resume_is_harmless_when_nothing_is_paused(controlled) -> None:
    controlled.native.resume_queries()
    controlled.native.resume_queries()

    assert controlled.answered()


def test_a_closed_transport_cannot_drain_and_ignores_a_resume(controlled) -> None:
    native = controlled.native
    native.close()

    assert native.resume_queries() is None
    began = time.monotonic()
    with pytest.raises(TimeoutError, match=DRAIN_ERROR):
        native.drain_queries()
    assert time.monotonic() - began < CUT_SHORT
    assert native.resume_queries() is None


def test_a_drain_does_not_keep_close_from_finishing(controlled) -> None:
    native = controlled.native
    parked = controlled.park()
    draining = controlled.drain_in_background()
    closing = Result(native.close)
    closing.start()
    controlled.release.set()

    closing.wait()
    assert draining.settle() and parked.settle()
    assert native.session_health()["state"] == "closed"
    with pytest.raises(TimeoutError, match=DRAIN_ERROR):
        native.drain_queries()
