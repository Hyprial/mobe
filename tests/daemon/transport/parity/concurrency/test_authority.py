"""One session, through the authority, while one of its own queries is blocked.

Decision record (file header; no inline comments by repository rule):
- What is asserted here are the operations that do not pass the authority's
  barrier: ``put``, a second ``query``, ``get_liveliness`` and
  ``session_health``. The authority's command pump makes a control command
  (declare, retire, reconfigure, close) wait for the running puts and queries
  before it, on both implementations; that ordering is the authority's
  documented behaviour and is not asserted either way here. The control
  commands during a blocked query are tested on the native transports, without
  the authority, in ``test_native.py``.
- A query that waits for its replies must not stop the session's other work.
  Before the fix, the Rust transport held one lock from sending a query until
  its last reply, so a ``put``, another query and a health read queued behind
  a query that was parked in a handler.
- The Python transport is the reference: every expected value below is what it
  does, measured through these fixtures before the assertions were written.
- Everything is declared and proved before the blocked query is sent. A
  subscription is proved by a sample reaching it, a handler by its answer.
- An operation passes when it finishes well before the blocked query's own
  timeout, not by a fixed number of seconds; on a transport that waits for the
  blocked query the operation takes that whole timeout and fails.
- Every blocked query is released in a ``finally``: the authority closes a
  session only once every handler it called has returned.
"""

from __future__ import annotations

import gc
import time

from mobe.core.runtime.ports import KeySpace

from ..support import Collector, reach, unique_actor
from ._blocked import (
    Blocked,
    Subscription,
    answered,
    assert_well_before_query_timeout,
    handler_key,
)


def _wait_until_visible(owner, token: str, *, timeout: float = 10.0) -> None:
    """Wait until ``owner``'s liveliness query answers with ``token``.

    A declared token reaches the other session after the declare returned, so
    one query at once can still see nothing: visibility is an event to wait
    for, not a fact of the return of ``declare_liveliness``.
    """

    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        if token in [sample.key for sample in owner.get_liveliness(token, timeout=1.0)]:
            return
        time.sleep(0.02)
    raise AssertionError(f"the token {token} never became visible to the asking session")


def _answering(peer, owner, key: str, answer: bytes):
    """Declare a handler that answers at once and wait until it is served."""

    def handler(selector, payload) -> list[tuple[str, bytes]]:
        del selector, payload
        return [(key, answer)]

    registration = peer.declare_query_handler(key, handler)
    answered(owner, key, answer)
    return registration


def test_a_put_is_delivered_while_a_query_is_blocked(pair) -> None:
    owner, peer = pair
    actor = unique_actor("actor")
    subscription = Subscription(peer, actor)
    subscription.ready(owner)
    blocked = Blocked(owner, peer, handler_key("blocked"))
    try:
        blocked.hold()
        began = time.monotonic()
        owner.put(subscription.keys.inbox(actor, "during"), b"during")
        delivered = subscription.received(b"during", timeout=1.0)
        seconds = time.monotonic() - began
    finally:
        blocked.release_and_join()

    assert_well_before_query_timeout(seconds, "a put")
    assert delivered, "the put was not delivered while the query was blocked"


def test_a_second_query_to_another_key_is_answered_while_a_query_is_blocked(pair) -> None:
    owner, peer = pair
    other_key = handler_key("other")
    _answering(peer, owner, other_key, b"other")
    blocked = Blocked(owner, peer, handler_key("blocked"))
    try:
        blocked.hold()
        began = time.monotonic()
        errors: list[str] = []
        samples = owner.query(other_key, b"during", errors=errors, timeout=20.0)
        seconds = time.monotonic() - began
    finally:
        blocked.release_and_join()

    assert_well_before_query_timeout(seconds, "the second query")
    assert errors == []
    assert [(sample.key, sample.payload) for sample in samples] == [(other_key, b"other")]


def test_get_liveliness_is_answered_while_a_query_is_blocked(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    token = keys.actor_liveliness(unique_actor("live"))
    peer.declare_liveliness(token)
    _wait_until_visible(owner, token)
    blocked = Blocked(owner, peer, handler_key("blocked"))
    try:
        blocked.hold()
        began = time.monotonic()
        try:
            samples = owner.get_liveliness(token, timeout=2.0)
        except TimeoutError as error:
            raise AssertionError(
                f"get_liveliness did not answer while a query was blocked: {error}"
            ) from error
        seconds = time.monotonic() - began
    finally:
        blocked.release_and_join()

    assert_well_before_query_timeout(seconds, "get_liveliness")
    assert [sample.key for sample in samples] == [token]


def test_session_health_answers_while_a_query_is_blocked(pair) -> None:
    owner, peer = pair
    blocked = Blocked(owner, peer, handler_key("blocked"))
    try:
        blocked.hold()
        began = time.monotonic()
        health = owner.session_health()
        seconds = time.monotonic() - began
    finally:
        blocked.release_and_join()

    assert_well_before_query_timeout(seconds, "session_health")
    assert health["closed"] is False
    assert health["degraded"] is False


def test_four_queries_are_in_their_handlers_at_once(pair) -> None:
    owner, peer = pair
    held = [Blocked(owner, peer, handler_key(f"parallel-{index}")) for index in range(4)]
    try:
        for one in held:
            one.prove_served()
        for index, one in enumerate(held, start=1):
            one.send()
            assert one.gate.entered == 1, "a key got two requests at once"
            assert sum(other.gate.entered for other in held) == index, (
                f"only {sum(other.gate.entered for other in held)} of {index} queries "
                "are in their handlers"
            )
    finally:
        for one in held:
            one.release_and_join()

    for one in held:
        samples, errors = one.results[0].value
        assert errors == [], f"the blocked query of {one.key} reported {errors}"
        assert [(sample.key, sample.payload) for sample in samples] == [(one.key, b"late")]


def test_the_caller_may_drop_a_registration_handle_and_still_receives(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    handle = peer.subscribe(keys.inbox_all(actor), seen)
    del handle
    gc.collect()
    reach(owner, seen, keys, actor)
    owner.put(keys.inbox(actor, "after"), b"after")
    assert seen.wait_until(lambda collector: collector.holds(b"after"), timeout=2.0), (
        "the subscription stopped delivering once the caller dropped its handle"
    )
