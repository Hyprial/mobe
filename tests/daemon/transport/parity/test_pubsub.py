"""Parity of ``put`` and ``subscribe`` through the authority, python and rust.

Decision record (file header; no inline comments by repository rule):
- The expected values are the behaviour of the Python transport, which is the
  shipping implementation. A rust case that differs fails and stays failing.
- ``generation`` on a sample is the authority's session generation, not wire
  data: it is asserted because callers fence stale callbacks with it.
- A subscription is in effect on the publishing session only once the link
  has carried its declaration there, and that moment differs per
  subscription: two subscriptions on one key were measured where one received
  and the other, declared just before it, did not. No test therefore relies on
  a second subscription as a readiness probe. Each test proves the
  subscriptions it asserts on by publishing into them (``reach`` /
  ``reach_all``), which also empties them, and asserts from that empty state.
"""

from __future__ import annotations

import threading
import time

import pytest

from mobe.core.runtime.ports import KeySpace

from .support import SILENCE, Collector, reach, reach_all, unique_actor


def test_a_put_reaches_a_subscriber_with_key_payload_and_kind(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("parity")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)

    owner.put(keys.inbox(actor, "m1"), b"hello")

    assert seen.wait()
    assert [(s.key, s.payload, s.kind) for s in seen.items] == [
        (keys.inbox(actor, "m1"), b"hello", "put")
    ]


def test_samples_carry_the_generation_the_declaration_was_made_under(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("generation")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    first = reach(owner, seen, keys, actor)

    owner.put(keys.inbox(actor, "m1"), b"g")

    assert seen.wait()
    assert all(isinstance(s.generation, int) for s in seen.items)
    assert {s.generation for s in seen.items} == {first.generation}


def test_puts_are_delivered_in_publish_order(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("order")
    total = 200
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)

    for index in range(total):
        owner.put(keys.inbox(actor, f"m{index}"), index.to_bytes(4, "big"))

    assert seen.wait_for(total), f"received {len(seen.items)} of {total}"
    order = [int.from_bytes(s.payload, "big") for s in seen.items]
    assert order == list(range(total))


def test_empty_and_large_payloads_arrive_unchanged(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("size")
    large = bytes(range(256)) * 4096
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)

    owner.put(keys.inbox(actor, "empty"), b"")
    owner.put(keys.inbox(actor, "large"), large)

    assert seen.wait_for(2)
    by_key = {s.key: s.payload for s in seen.items}
    assert by_key[keys.inbox(actor, "empty")] == b""
    assert by_key[keys.inbox(actor, "large")] == large


def test_a_wildcard_subscription_matches_every_message_of_one_actor(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor, other = unique_actor("wild"), unique_actor("other")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)

    owner.put(keys.inbox(actor, "m1"), b"one")
    owner.put(keys.inbox(actor, "nested/m2"), b"two")
    owner.put(keys.inbox(other, "m3"), b"not for this subscriber")

    assert seen.wait_for(2)
    assert sorted(seen.payloads()) == [b"one", b"two"]
    assert sorted(s.key for s in seen.items) == sorted(
        [keys.inbox(actor, "m1"), keys.inbox(actor, "nested/m2")]
    )


def test_one_message_reaches_each_of_two_subscribers(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("fanout")
    first, second = Collector(), Collector()
    peer.subscribe(keys.inbox_all(actor), first)
    peer.subscribe(keys.inbox_all(actor), second)
    reach_all(owner, keys, actor, first, second)

    owner.put(keys.inbox(actor, "m1"), b"both")

    assert first.wait() and second.wait()
    assert first.payloads() == second.payloads() == [b"both"]


def test_two_sessions_of_the_same_key_do_not_cross(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    left, right = unique_actor("left"), unique_actor("right")
    seen_left, seen_right = Collector(), Collector()
    peer.subscribe(keys.inbox_all(left), seen_left)
    peer.subscribe(keys.inbox_all(right), seen_right)
    reach(owner, seen_left, keys, left)
    reach(owner, seen_right, keys, right)

    owner.put(keys.inbox(left, "m"), b"L")
    owner.put(keys.inbox(right, "m"), b"R")

    assert seen_left.wait() and seen_right.wait()
    assert seen_left.payloads() == [b"L"]
    assert seen_right.payloads() == [b"R"]


def test_a_closed_subscription_stops_receiving_and_the_others_continue(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("close")
    closed, kept = Collector(), Collector()
    closing = peer.subscribe(keys.inbox_all(actor), closed)
    peer.subscribe(keys.inbox_all(actor), kept)
    reach_all(owner, keys, actor, closed, kept)

    closing.close()
    owner.put(keys.inbox(actor, "after"), b"after-close")

    assert kept.wait(), "the subscriber that stayed open did not receive"
    owner.put(keys.inbox(actor, "second"), b"second")
    assert kept.wait_for(2)
    assert kept.payloads() == [b"after-close", b"second"]
    assert not closed.wait(SILENCE), "the closed subscription still received"


def test_closing_a_subscription_twice_is_harmless_and_it_stays_closed(pair) -> None:
    """The closed subscription was receiving before it was closed.

    ``reach`` proves that on the subscription itself; the silence afterwards is
    the bounded wait of ``SILENCE`` seconds, as in the test above it.
    """

    owner, peer = pair
    keys = KeySpace()
    actor, witness_actor = unique_actor("twice"), unique_actor("witness")
    seen, confirm = Collector(), Collector()
    registration = peer.subscribe(keys.inbox_all(actor), seen)
    witness = peer.subscribe(keys.inbox_all(witness_actor), confirm)
    reach(owner, seen, keys, actor)

    registration.close()
    registration.close()
    owner.put(keys.inbox(actor, "m"), b"unseen")
    owner.put(keys.inbox(witness_actor, "m"), b"witness")
    assert confirm.wait(), "the session stopped delivering after a double close"

    witness2_actor = unique_actor("witness2")
    later = Collector()
    witness2 = peer.subscribe(keys.inbox_all(witness2_actor), later)
    reach(owner, later, keys, witness2_actor)
    owner.put(keys.inbox(witness2_actor, "m"), b"witness2")
    try:
        assert later.wait(), "the session stopped delivering after a double close"
        assert later.payloads() == [b"witness2"]
        assert not seen.wait(SILENCE), "the closed subscription still received"
    finally:
        witness2.close()
        witness.close()


def test_a_subscriber_callback_that_raises_does_not_stop_delivery(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("raising")
    good, failures = Collector(), Collector()

    def broken(sample) -> None:
        failures(sample)
        raise ValueError("subscriber callback failure")

    peer.subscribe(keys.inbox_all(actor), broken)
    peer.subscribe(keys.inbox_all(actor), good)
    reach_all(owner, keys, actor, failures, good)

    for index in range(3):
        owner.put(keys.inbox(actor, f"m{index}"), b"ok")

    assert good.wait_for(3)
    assert failures.wait_for(3), "the raising callback was not called for every publish"
    assert sorted(s.key.rsplit("/", 1)[-1] for s in failures.items) == ["m0", "m1", "m2"]


def test_concurrent_puts_from_several_threads_all_arrive(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("threads")
    threads, per_thread = 8, 25
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)
    errors: list[BaseException] = []

    def publish(thread_index: int) -> None:
        try:
            for index in range(per_thread):
                owner.put(keys.inbox(actor, f"t{thread_index}-m{index}"), f"{thread_index}:{index}".encode())
        except BaseException as error:  # noqa: BLE001 - reported by the assertion below
            errors.append(error)

    workers = [threading.Thread(target=publish, args=(index,)) for index in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    assert not any(worker.is_alive() for worker in workers)
    assert errors == []

    assert seen.wait_for(threads * per_thread), f"received {len(seen.items)} of {threads * per_thread}"
    assert len({s.key for s in seen.items}) == threads * per_thread


def test_a_put_with_enough_time_arrives(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("bounded")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)

    owner.put(keys.inbox(actor, "m1"), b"in time", timeout=5.0)

    assert seen.wait()
    assert seen.payloads() == [b"in time"]


def test_the_native_put_refuses_an_expired_end_time(pair) -> None:
    """Called below the authority, whose own check would hide a missing native one."""

    owner, peer = pair
    keys = KeySpace()
    actor = unique_actor("expired")
    seen = Collector()
    peer.subscribe(keys.inbox_all(actor), seen)
    reach(owner, seen, keys, actor)

    with pytest.raises(TimeoutError):
        owner._native.put(keys.inbox(actor, "late"), b"late", deadline=time.monotonic())
    owner._native.put(keys.inbox(actor, "m1"), b"next", deadline=time.monotonic() + 5.0)

    assert seen.wait()
    assert seen.payloads() == [b"next"]
