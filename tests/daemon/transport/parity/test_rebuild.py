"""Parity of ``TransportControl`` and of rebuilding a session.

Decision record (file header; no inline comments by repository rule):
- The control surface is read through the authority, as the daemon reads it.
  ``TransportControl`` in core/runtime/ports/transport/api.py is the contract:
  each of its members has at least one test here.
- The expected values are the behaviour of the Python transport, measured
  through these fixtures before the assertions were written. Where the Rust
  transport departs from the contract itself (``link_diagnostic_counters`` is
  declared to return a dict) the test asserts the contract and the Python
  behaviour together, and stays failing on rust.
- A rebuilt session is proved by its registrations working again, never by a
  timer: each test uses a registration made before the rebuild and waits for
  the sample or reply it produces after it.
- ``generation`` is read from two places that mean different things: a
  sample's ``generation`` is the authority's, and ``session_health()`` carries
  the native transport's. Both are asserted where the daemon reads them.
- No assertion is made on the first publish after a subscribe: the publisher
  is told about the declaration over the link, later than the call returns.
  Before a rebuild a test calls ``reach`` (``support.py``: numbered probes
  until the subscription holds one, which leaves nothing earlier in flight)
  and asserts on the sample it returned. After a rebuild the subscription is
  proved by ``still_receives``, which empties the collector again, so every
  assertion starts from a collector that holds nothing. Where a test asserts
  that a subscription receives nothing, the wait is bounded and is written
  as such.
"""

from __future__ import annotations

import threading
import time

import pytest

from mobe.core.runtime.ports import KeySpace, TransportClosed, TransportControl

from .conftest import open_native, open_session
from .support import (
    Collector,
    free_endpoint,
    reach,
    reach_all,
    still_receives,
    unique_actor,
    wait_until,
)


def test_the_authority_is_a_transport_control(listener) -> None:
    assert isinstance(listener, TransportControl)


def test_config_is_the_configuration_the_session_was_built_with(listener) -> None:
    config = listener.config

    assert config.mode == "peer"
    assert len(config.listen) == 1
    assert config.connect == ()


def test_transport_info_names_the_implementation_and_the_zenoh_version(listener, impl: str) -> None:
    info = listener.transport_info()

    assert info["impl"] == impl
    assert info["zenohVersion"] == "1.9.0"


def test_session_health_reports_an_open_session(listener) -> None:
    health = listener.session_health()

    assert health["state"] == "open"
    assert health["closed"] is False
    assert health["rebuilding"] is False
    assert health["degraded"] is False
    assert health["recoveryAttempts"] == 0
    assert health["recoveryLastError"] is None


def test_session_health_starts_at_generation_zero(listener) -> None:
    """Difference, kept failing on rust: the native generation starts at one.

    The authority numbers its own generations from one, and the sample it
    hands a callback carries that number. The Python transport reports its
    native generation from zero; the Rust transport reports one for a new
    session, so the two transports disagree on what a caller sees before any
    rebuild. This asserts the Python value.
    """

    assert listener.session_health()["generation"] == 0


def test_lock_holder_is_none_when_nothing_holds_the_transport_lock(listener) -> None:
    assert listener.lock_holder() is None


def test_link_diagnostic_counters_is_a_mapping_of_counter_names_to_integers(listener) -> None:
    """Difference, kept failing on rust: the call raises TypeError there.

    ``TransportControl`` declares ``dict[str, int]``. The Rust binding returns
    a tuple, which the authority cannot turn into a dict. The one product
    caller swallows the error and reports zero, so no test reached it.
    """

    counters = listener.link_diagnostic_counters()

    assert isinstance(counters, dict)
    assert set(counters) == {"map_peer_remap", "zenoh_link_delete"}
    assert all(isinstance(value, int) for value in counters.values())
    assert counters == {"map_peer_remap": 0, "zenoh_link_delete": 0}


def test_the_projection_and_the_callback_pool_report_a_quiet_session(listener) -> None:
    projection = listener.projection()
    pool = listener.callback_pool_snapshot()

    assert (projection.pending, projection.registrations, projection.rejected) == (0, 0, 0)
    assert projection.closed is False
    assert (pool.registrations, pool.outstanding, pool.retired) == (0, 0, 0)
    assert pool.workers > 0


def test_set_endpoint_peers_accepts_an_empty_mapping(listener) -> None:
    listener.set_endpoint_peers({})


def test_set_endpoint_peers_names_a_peer_endpoint(listener) -> None:
    listener.set_endpoint_peers({"tcp/127.0.0.1:1": "node-a"})


def test_a_sample_carries_the_generation_of_the_authority(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    first = reach(owner, seen, keys, actor)
    assert first.generation == 1

    owner.put(keys.inbox(actor, "m"), b"payload")

    assert seen.wait()
    assert [sample.generation for sample in seen.items] == [1]


def test_reconfigure_connect_replaces_the_endpoints_the_session_dials(listener) -> None:
    first, second = free_endpoint(), free_endpoint()

    listener.reconfigure_connect((first,))
    assert listener.config.connect == (first,)
    listener.reconfigure_connect((second,))
    assert listener.config.connect == (second,)


def test_reconfigure_connect_to_nothing_leaves_the_session_dialing_nothing(listener) -> None:
    listener.reconfigure_connect((free_endpoint(),))
    before = listener.config.connect
    assert len(before) == 1

    listener.reconfigure_connect(())

    assert listener.config.connect == ()


def test_a_session_that_redials_reconnects_to_a_peer_it_was_not_connected_to(impl: str) -> None:
    """The rebuild is what joins two sessions that were started apart."""

    endpoint = free_endpoint()
    holder = open_session(impl, listen=(endpoint,))
    joiner = open_session(impl, listen=(free_endpoint(),))
    try:
        keys = KeySpace()
        actor = unique_actor("actor")
        seen = Collector()
        holder.subscribe(keys.inbox_all(actor), seen)
        for _ in range(5):
            joiner.put(keys.inbox(actor, "before"), b"")
            assert not seen.wait(0.1), "the sessions were connected before the rebuild"

        joiner.reconfigure_connect((endpoint,))

        assert still_receives(joiner, seen, keys, actor) is not None, (
            "the rebuilt session did not connect to the peer"
        )
        assert joiner.config.connect == (endpoint,)
    finally:
        joiner.close()
        holder.close()


def test_a_subscription_made_before_a_rebuild_still_receives_after_it(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)

    owner.reconfigure_connect((free_endpoint(),))
    assert still_receives(owner, seen, keys, actor) is not None, (
        "the subscription made before the rebuild received nothing after it"
    )
    owner.put(keys.inbox(actor, "after"), b"after")

    assert seen.wait()
    assert [(s.key, s.payload) for s in seen.items] == [(keys.inbox(actor, "after"), b"after")]


def test_a_subscription_declared_after_a_rebuild_is_tagged_with_the_new_generation(linked) -> None:
    owner, peer = linked.owner, linked.peer
    keys = KeySpace()
    actor = unique_actor("actor")
    before = Collector()
    peer.subscribe(keys.inbox_all(actor), before)
    first = reach(owner, before, keys, actor)

    peer.reconfigure_connect((linked.endpoint,))
    after = Collector()
    peer.subscribe(keys.inbox_all(actor), after)
    fresh = reach(owner, after, keys, actor)

    assert first.generation == 1
    assert fresh.generation == 2


def test_a_subscription_declared_before_a_rebuild_reports_the_new_generation_after_it(linked) -> None:
    """The authority re-declares under the new generation and the callback sees it."""

    owner, peer = linked.owner, linked.peer
    keys = KeySpace()
    actor = unique_actor("actor")
    old = Collector()
    peer.subscribe(keys.inbox_all(actor), old)
    first = reach(owner, old, keys, actor)

    peer.reconfigure_connect((linked.endpoint,))
    fresh = still_receives(owner, old, keys, actor)
    assert fresh is not None, "the subscription declared before the rebuild received nothing"

    assert first.generation == 1
    assert fresh.generation == 2


def test_the_listener_that_redials_keeps_receiving_from_its_peer(linked) -> None:
    owner, peer = linked.owner, linked.peer
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)

    owner.reconfigure_connect((linked.endpoint,))

    assert still_receives(owner, seen, keys, actor) is not None, (
        "the peer's subscription received nothing after the owner rebuilt"
    )


def _queryable_that_answers(peer, owner, keys: KeySpace) -> tuple[str, Collector]:
    """Declare a queryable and wait until the owner's get is answered."""

    key = keys.custody_receipt(unique_actor("sender"), "m1")
    calls = Collector()

    def handler(selector):
        calls(selector)
        return b"answer"

    peer.declare_queryable(key, handler)
    assert wait_until(lambda: [s.payload for s in owner.get(key, timeout=0.5)] == [b"answer"], timeout=10.0), (
        "the queryable never answered before the rebuild"
    )
    return key, calls


def test_a_queryable_declared_before_a_rebuild_still_answers_after_it(linked) -> None:
    owner, peer = linked.owner, linked.peer
    keys = KeySpace()
    key, calls = _queryable_that_answers(peer, owner, keys)
    served = len(calls.items)

    peer.reconfigure_connect((linked.endpoint,))
    assert wait_until(lambda: [s.payload for s in owner.get(key, timeout=0.5)] == [b"answer"], timeout=10.0), (
        "the queryable declared before the rebuild answered nothing after it"
    )

    assert len(calls.items) == served + 1
    assert calls.items[-1] == key


def test_a_liveliness_token_declared_before_a_rebuild_is_still_live_after_it(linked) -> None:
    owner, peer = linked.owner, linked.peer
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    token = peer.declare_liveliness(key)
    try:
        assert wait_until(lambda: [s.key for s in owner.get_liveliness(key)] == [key], timeout=10.0)

        peer.reconfigure_connect((linked.endpoint,))

        assert wait_until(lambda: [s.key for s in owner.get_liveliness(key)] == [key], timeout=10.0), (
            "the token declared before the rebuild is not live after it"
        )
    finally:
        token.close()


def test_a_liveliness_observer_declared_before_a_rebuild_still_sees_new_tokens(linked) -> None:
    owner, peer = linked.owner, linked.peer
    keys = KeySpace()
    probe = keys.actor_liveliness(unique_actor("probe"))
    watched = keys.actor_liveliness(unique_actor("watched"))
    seen = Collector()
    peer.observe_liveliness(f"{keys.prefix}/liveliness/actor/*", seen)
    probe_token = owner.declare_liveliness(probe)
    assert seen.wait(), "the observer never saw a token before the rebuild"
    probe_token.close()
    assert seen.wait_for(2), "the observer never saw the probe token being dropped"
    seen.reset()

    peer.reconfigure_connect((linked.endpoint,))
    token = owner.declare_liveliness(watched)
    try:
        assert seen.wait(), "the observer declared before the rebuild saw nothing after it"
        assert [(s.key, s.kind) for s in seen.items] == [(watched, "put")]
    finally:
        token.close()


def test_rebuild_hooks_run_in_order_on_each_rebuild(listener) -> None:
    events: list[str] = []
    listener.on_rebuild(lambda: events.append("rebuild"))
    listener.on_rebuild_complete(lambda: events.append("complete"))

    listener.reconfigure_connect((free_endpoint(),))

    assert events == ["rebuild", "complete"]
    listener.reconfigure_connect((free_endpoint(),))
    assert events == ["rebuild", "complete", "rebuild", "complete"]


def test_a_rebuild_hook_sees_the_session_open_and_the_registration_still_declared(listener) -> None:
    keys = KeySpace()
    seen: list[dict[str, object]] = []

    def hook():
        seen.append(
            {
                "state": listener.session_health()["state"],
                "registrations": listener.projection().registrations,
            }
        )

    listener.subscribe(keys.inbox_all(unique_actor("actor")), Collector())
    listener.on_rebuild(hook)
    listener.reconfigure_connect((free_endpoint(),))

    assert len(seen) == 1
    assert seen[0]["state"] == "open"
    assert seen[0]["registrations"] == 1


def test_a_cancelled_rebuild_hook_does_not_run(listener) -> None:
    events: list[str] = []
    cancel = listener.on_rebuild(lambda: events.append("rebuild"))
    cancel()

    listener.reconfigure_connect((free_endpoint(),))

    assert events == []


def test_a_complete_hook_runs_after_the_rebuild_hooks(listener) -> None:
    events: list[str] = []
    listener.on_rebuild_complete(lambda: events.append("complete"))
    listener.on_rebuild(lambda: events.append("rebuild"))

    listener.reconfigure_connect((free_endpoint(),))

    assert events == ["rebuild", "complete"]


def test_a_rebuild_hook_that_raises_fails_the_rebuild_and_raises_to_the_caller(linked) -> None:
    """A raising ``on_rebuild`` hook is not swallowed: the rebuild does not complete.

    Measured on the Python transport: the hook's error reaches the caller of
    ``reconfigure_connect``; a registration made before the rebuild receives
    nothing afterwards; and ``session_health`` still reports an open session
    that is not rebuilding, so the failure is visible only through the error.
    The test asserts that behaviour: it records what the daemon sees when one
    of its rebuild hooks is broken. The hook runs more than once: the reopen
    wakes recovery (#1934), which tries again at once and then backs off, so
    the number of calls at any moment is a matter of timing.
    """

    owner, peer = linked.owner, linked.peer
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)
    calls: list[str] = []

    def broken():
        calls.append("rebuild")
        raise ValueError("hook failure")

    peer.on_rebuild(broken)
    with pytest.raises(ValueError, match="hook failure"):
        peer.reconfigure_connect((linked.endpoint,))

    assert calls
    assert still_receives(owner, seen, keys, actor, probes=20) is None, (
        "the registration still works after a failed rebuild"
    )
    health = peer.session_health()
    assert health["state"] == "open"
    assert health["rebuilding"] is False


def test_a_complete_hook_that_raises_is_not_raised_to_the_caller(linked) -> None:
    owner, peer = linked.owner, linked.peer
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)
    order: list[str] = []

    def broken():
        order.append("complete")
        raise ValueError("hook failure")

    peer.on_rebuild(lambda: order.append("rebuild"))
    peer.on_rebuild_complete(broken)
    peer.reconfigure_connect((linked.endpoint,))

    assert order == ["rebuild", "complete"]
    assert still_receives(owner, seen, keys, actor) is not None, (
        "the registration did not survive a raising complete hook"
    )


def test_each_rebuild_moves_to_the_next_generation(linked) -> None:
    owner, peer = linked.owner, linked.peer
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    first = reach(owner, seen, keys, actor)
    assert first.generation == 1

    for expected in (2, 3, 4):
        peer.reconfigure_connect((linked.endpoint,))
        fresh = still_receives(owner, seen, keys, actor)
        assert fresh is not None, f"nothing arrived after rebuild {expected - 1}"
        assert fresh.generation == expected


def test_a_registration_closed_before_a_rebuild_stays_closed_after_it(linked) -> None:
    owner, peer = linked.owner, linked.peer
    keys = KeySpace()
    actor = unique_actor("actor")
    closed, kept = Collector(), Collector()
    closing = peer.subscribe(keys.inbox_all(actor), closed)
    peer.subscribe(keys.inbox_all(actor), kept)
    before, open_before = reach_all(owner, keys, actor, closed, kept)
    assert before.generation == open_before.generation == 1
    closing.close()

    peer.reconfigure_connect((linked.endpoint,))
    fresh = still_receives(owner, kept, keys, actor)
    assert fresh is not None, "the open subscription received nothing after the rebuild"

    assert closed.items == [], "the registration closed before the rebuild came back"
    assert fresh.generation == 2


def test_a_registration_declared_after_a_rebuild_can_be_closed(listener) -> None:
    keys = KeySpace()
    listener.reconfigure_connect((free_endpoint(),))
    seen = Collector()
    registration = listener.subscribe(keys.inbox_all(unique_actor("actor")), seen)

    registration.close()

    assert listener.projection().registrations == 0


def test_closing_a_session_twice_is_harmless(listener) -> None:
    listener.close()

    listener.close()
    listener.close(0.0)

    assert listener.session_health()["state"] == "closed"


def test_a_closed_session_reports_itself_closed(listener) -> None:
    listener.close()

    health = listener.session_health()
    assert health["state"] == "closed"
    assert health["closed"] is True
    assert health["rebuilding"] is False
    assert listener.projection().closed is True
    assert listener.callback_pool_snapshot().closing is True


@pytest.mark.parametrize(
    "call, message",
    [
        (lambda s, k: s.put(k.inbox("actor", "m"), b""), "transport authority closed or overloaded"),
        (lambda s, k: s.get(k.custody_receipt("sender", "m"), timeout=0.2), "transport authority closed or overloaded"),
        (lambda s, k: s.query(f"{k.prefix}/feed-read/device", b"", timeout=0.2), "transport authority closed or overloaded"),
        (
            lambda s, k: s.get_liveliness(k.actor_liveliness("actor"), timeout=0.2),
            "transport authority closed or overloaded",
        ),
        (lambda s, k: s.reconfigure_connect(("tcp/127.0.0.1:1",)), "transport authority closed or overloaded"),
        (lambda s, k: s.subscribe(k.inbox_all("actor"), lambda sample: None), "transport authority closed"),
        (lambda s, k: s.declare_queryable(k.custody_receipt("sender", "m"), lambda selector: None), "transport authority closed"),
        (
            lambda s, k: s.declare_query_handler(f"{k.prefix}/feed-read/device", lambda selector, payload: []),
            "transport authority closed",
        ),
        (lambda s, k: s.declare_liveliness(k.actor_liveliness("actor")), "transport authority closed"),
        (lambda s, k: s.observe_liveliness(k.actor_liveliness("actor"), lambda sample: None), "transport authority closed"),
        (lambda s, k: s.on_rebuild(lambda: None), "transport hook capacity exhausted or closed"),
        (lambda s, k: s.on_rebuild_complete(lambda: None), "transport hook capacity exhausted or closed"),
    ],
    ids=[
        "put",
        "get",
        "query",
        "get_liveliness",
        "reconfigure_connect",
        "subscribe",
        "declare_queryable",
        "declare_query_handler",
        "declare_liveliness",
        "observe_liveliness",
        "on_rebuild",
        "on_rebuild_complete",
    ],
)
def test_a_call_on_a_closed_session_raises_runtime_error_with_a_stable_message(listener, call, message: str) -> None:
    """The errors a caller sees after close are RuntimeError with fixed text.

    No port error type is used here: a caller cannot tell "closed" from
    "overloaded" by the type. The tests record the messages so that a change
    in either transport is noticed.
    """

    listener.close()

    with pytest.raises(RuntimeError, match=f"^{message}$"):
        call(listener, KeySpace())


@pytest.mark.parametrize("what", ["subscription", "token"])
def test_closing_a_registration_of_a_closed_session_raises(listener, what: str) -> None:
    """A registration does not outlive its session: closing it afterwards raises.

    Product callers close registrations before the session, or guard the call.
    The test records the behaviour so that both transports keep agreeing.
    """

    keys = KeySpace()
    registration = (
        listener.subscribe(keys.inbox_all("actor"), Collector())
        if what == "subscription"
        else listener.declare_liveliness(keys.actor_liveliness("actor"))
    )
    listener.close()

    with pytest.raises(RuntimeError, match="^transport authority closed or overloaded$"):
        registration.close()


def test_the_status_of_a_closed_session_can_still_be_read(listener, impl: str) -> None:
    listener.close()

    assert listener.session_health()["closed"] is True
    assert listener.transport_info()["impl"] == impl
    assert len(listener.config.listen) == 1
    assert listener.callback_pool_snapshot().closing is True
    assert listener.projection().closed is True


@pytest.mark.parametrize(
    "endpoint",
    [
        "not an endpoint",
        "127.0.0.1:1",
        "",
        "tcp/127.0.0.1",
        "tcp/127.0.0.1:not-a-port",
        "tcp/:7447",
        "tcp/127.0.0.1:7447?x=y",
        "tcp/127.0.0.1:7447#cfg",
    ],
    ids=["no-scheme", "no-scheme-with-port", "empty", "no-port", "port-not-a-number", "no-host", "query", "fragment"],
)
def test_a_malformed_endpoint_is_refused_and_leaves_the_session_untouched(listener, impl: str, endpoint: str) -> None:
    """Both transports refuse a malformed locator before touching the session.

    Each raises its own type: ValueError on python, TransportConfigInvalid on
    rust, a subclass of ValueError. The test asserts the common parent and
    then the exact type per implementation, so a change on either side is
    noticed (parity-rulings.md, 5b, same shape as the empty key).
    """

    with pytest.raises(ValueError) as refused:
        listener.reconfigure_connect((endpoint,))

    assert type(refused.value).__name__ == ("TransportConfigInvalid" if impl == "rust" else "ValueError")
    assert listener.config.connect == ()
    assert listener.session_health()["state"] == "open"
    keys = KeySpace()
    registration = listener.subscribe(keys.inbox_all(unique_actor("actor")), Collector())
    registration.close()


def test_a_dead_native_session_reports_closed_health_and_allows_authority_close(
    listener, impl: str
) -> None:
    """When the native session dies underneath, health reports closed on both transports.

    Shared fields match identically, including ``counters``: both transports
    report only ``zenoh_link_delete`` there, as the Python transport does.
    Closing the authority afterwards remains safe.
    """

    listener._native.close()

    health = listener.session_health()
    assert health["state"] == "closed"
    assert health["closed"] is True
    assert health["rebuilding"] is False
    assert health["rebuildingSinceMs"] is None
    assert health["degraded"] is False
    assert health["recoveryAttempts"] == 0
    assert health["recoveryLastError"] is None
    assert health["generation"] == 0
    assert health["counters"] == {"zenoh_link_delete": 0}

    listener.close()


@pytest.mark.parametrize("all_replies", [False, True])
def test_a_payload_query_on_a_dead_native_session_raises_transport_closed(
    listener, impl: str, all_replies: bool
) -> None:
    """Both transports report closure and settle the query in both reply modes.

    The Python transport preserves the original ZError as the exception cause.
    """

    listener._native.close()
    assert listener.projection().closed is False

    with pytest.raises(TransportClosed, match="session closed") as raised:
        listener.query(KeySpace().feed_read("device"), b"req", all_replies=all_replies, timeout=0.5)

    if impl == "python":
        cause = raised.value.__cause__
        assert cause is not None
        assert type(cause).__name__ == "ZError"
        assert "session closed" in str(cause)

    projection = listener.projection()
    assert projection.registrations == 0
    assert projection.pending == 0

    listener.close()
    assert listener.projection().closed is True


@pytest.mark.parametrize(
    ("call", "py_type", "py_match"),
    [
        (lambda s, k: s.put(k.inbox("actor", "m"), b"payload"), "ZError", "session closed"),
        (
            lambda s, k: s.get(k.custody_receipt("sender", "m"), timeout=0.5),
            "ZError",
            "session closed",
        ),
        (
            lambda s, k: s.get_liveliness(k.actor_liveliness("actor"), timeout=0.5),
            "ZError",
            "session closed",
        ),
        (
            lambda s, k: s.subscribe(k.inbox_all(unique_actor("a")), Collector()),
            "RuntimeError",
            "session closed and reopen failed",
        ),
        (
            lambda s, k: s.declare_queryable(k.custody_receipt("sender", "m"), lambda _s: None),
            "RuntimeError",
            "transport query registrations are closing",
        ),
        (
            lambda s, k: s.declare_query_handler(
                f"{k.prefix}/feed-read/device", lambda _s, _p: []
            ),
            "RuntimeError",
            "transport query registrations are closing",
        ),
        (
            lambda s, k: s.declare_liveliness(k.actor_liveliness(unique_actor("a"))),
            "RuntimeError",
            "session closed and reopen failed",
        ),
        (
            lambda s, k: s.observe_liveliness(
                k.actor_liveliness(unique_actor("a")), Collector()
            ),
            "RuntimeError",
            "session closed and reopen failed",
        ),
    ],
    ids=[
        "put",
        "get",
        "get_liveliness",
        "subscribe",
        "declare_queryable",
        "declare_query_handler",
        "declare_liveliness",
        "observe_liveliness",
    ],
)
def test_a_dead_native_session_fails_closed_for_data_and_declarations(
    listener, impl: str, call, py_type: str, py_match: str
) -> None:
    """The remaining data and declaration calls fail closed after native closure.

    Rust raises ``TransportClosed('session closed')`` for every operation here.
    Python still raises raw ``ZError('session closed')`` for put, get and
    liveliness reads, and ``RuntimeError`` for declarations. Both settle pending
    and registration slots, and the authority can still be closed. Payload
    queries have their own regression above.
    """

    listener._native.close()

    with pytest.raises(Exception) as raised:
        call(listener, KeySpace())

    if impl == "rust":
        assert isinstance(raised.value, TransportClosed)
        assert "session closed" in str(raised.value)
    else:
        assert type(raised.value).__name__ == py_type
        assert py_match in str(raised.value)

    projection = listener.projection()
    assert projection.registrations == 0
    assert projection.pending == 0
    listener.close()


def test_the_authority_is_woken_by_a_reopen_of_the_native_session(listener) -> None:
    """The wake-up of #1934: without the hook, recovery waits for its timer.

    The authority looks the hook up with ``getattr`` and goes on without it,
    so a transport that lacks it fails nowhere else.
    """

    assert listener._native_rebuild_unhook is not None


def test_the_native_reopen_hook_runs_after_the_new_session_is_installed(listener) -> None:
    """The generation shows it: recovery declares again on what it finds then.

    The state is not asserted. The Python transport still reports
    ``rebuilding`` here, because it runs the hook before its replay.
    """

    native = listener._native
    keys = KeySpace()
    generations: list[int] = []

    def record() -> None:
        generations.append(native.session_health()["generation"])

    before = native.session_health()["generation"]
    remove = native.on_rebuild(record)
    listener.reconfigure_connect((free_endpoint(),))
    assert wait_until(lambda: bool(generations)), "the hook did not run after the reopen"
    assert generations == [before + 1]

    getattr(remove, "close", remove)()
    listener.reconfigure_connect((free_endpoint(),))
    listener.put(keys.inbox(unique_actor("actor"), "after"), b"")
    assert len(generations) == 1, "the hook ran after it was removed"


@pytest.fixture
def native_pair(impl: str):
    endpoint = free_endpoint()
    listener = open_native(impl, listen=(endpoint,))
    client = open_native(impl, connect=(endpoint,))
    try:
        yield listener, client
    finally:
        client.close()
        listener.close()


def _put_until(client, key: str, entered: threading.Event) -> None:
    deadline = time.monotonic() + 10.0
    while not entered.is_set() and time.monotonic() < deadline:
        client.put(key, b"probe")
        entered.wait(0.05)
    assert entered.is_set()


def test_a_subscriber_callback_may_close_its_own_native_transport(native_pair) -> None:
    listener, client = native_pair
    finished = threading.Event()
    failures: list[BaseException] = []

    def close(_sample) -> None:
        try:
            listener.close()
        except BaseException as error:
            failures.append(error)
        finally:
            finished.set()

    _registration = listener.subscribe("mobe/v1/inbox/actor/message", close, generation=1)
    _put_until(client, "mobe/v1/inbox/actor/message", finished)

    assert finished.wait(6.0)
    assert failures == []
    assert listener.session_health()["state"] == "closed"


def test_a_blocked_subscriber_costs_native_close_a_second_and_one_warning(
    native_pair, caplog: pytest.LogCaptureFixture
) -> None:
    listener, client = native_pair
    entered, release = threading.Event(), threading.Event()

    def blocked(_sample) -> None:
        entered.set()
        release.wait(15.0)

    _registration = listener.subscribe("mobe/v1/inbox/actor/message", blocked, generation=1)
    _put_until(client, "mobe/v1/inbox/actor/message", entered)
    try:
        started = time.monotonic()
        listener.close()
        assert time.monotonic() - started < 3.0
        warnings = [
            record
            for record in caplog.records
            if record.getMessage().startswith("zenoh.thread.still_running name=mobe-zenoh-callback-")
        ]
        assert len(warnings) == 1
    finally:
        release.set()


def test_a_query_handler_that_closes_its_native_transport_times_out(native_pair) -> None:
    listener, client = native_pair
    finished = threading.Event()
    failures: list[BaseException] = []

    def close(_selector):
        try:
            listener.close()
        except BaseException as error:
            failures.append(error)
        finally:
            finished.set()
        return b"after-close"

    _registration = listener.declare_queryable("mobe/v1/msg/status/node", close, generation=1)
    deadline = time.monotonic() + 15.0
    while not finished.is_set() and time.monotonic() < deadline:
        client.get("mobe/v1/msg/status/node", timeout=0.2)

    assert finished.is_set()
    assert len(failures) == 1
    assert isinstance(failures[0], TimeoutError)
    assert str(failures[0]) == "native query effects did not drain"
