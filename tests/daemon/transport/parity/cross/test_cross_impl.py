"""One python session and one rust session talking to each other, both directions.

Decision record (file header; no inline comments by repository rule):
- Each test runs twice: with python listening and rust dialing, and with rust
  listening and python dialing. ``side`` is the implementation that holds the
  registration (subscribes, answers, declares a token); the other side sends.
  A mixed network is the state during a rolling upgrade, so both directions
  are cases of their own.
- The expected values are the ones the same-implementation tests assert. A
  difference here is a wire difference: one transport produces or accepts
  something the other does not.
- The query-handler cases are expected to fail while the rust side cannot run
  a handler (parity-rulings.md, 1): they fail when rust holds the handler and
  pass when python holds it and rust only asks. They stay in the file so that
  the fix is shown to work across the wire as well.
- A subscription is proved by a probe that reached it, never by the publish
  the test asserts on (``reach`` / ``still_receives``, see support.py).
"""

from __future__ import annotations

import pytest

from mobe.core.runtime.ports import KeySpace

from ..conftest import open_session
from ..support import Collector, free_endpoint, reach, still_receives, unique_actor, wait_until

SIDES = (("python", "rust"), ("rust", "python"))


@pytest.fixture
def mixed(request: pytest.FixtureRequest):
    """Two sessions of different implementations, connected over loopback."""

    holder_impl, sender_impl = request.param
    endpoint = free_endpoint()
    holder = open_session(holder_impl, listen=(endpoint,))
    try:
        sender = open_session(sender_impl, connect=(endpoint,))
    except BaseException:
        holder.close()
        raise
    try:
        yield holder, sender
    finally:
        sender.close()
        holder.close()


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "mixed" in metafunc.fixturenames:
        metafunc.parametrize("mixed", SIDES, ids=["python-holds", "rust-holds"], indirect=True)


def _feed_read_key(keys: KeySpace) -> str:
    return f"{keys.prefix}/feed-read/{keys.encode_identity(unique_actor('device'))}"


def test_a_put_crosses_from_one_implementation_to_the_other(mixed) -> None:
    holder, sender = mixed
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    holder.subscribe(keys.inbox_all(actor), seen)
    payload = bytes(range(256)) * 512

    assert reach(sender, seen, keys, actor) is not None, "no publish crossed"
    sender.put(keys.inbox(actor, "payload"), payload)

    assert seen.wait()
    assert [(s.key, s.payload, s.kind) for s in seen.items] == [(keys.inbox(actor, "payload"), payload, "put")]


def test_a_get_crosses_and_the_holder_implementation_answers(mixed) -> None:
    holder, sender = mixed
    keys = KeySpace()
    key = keys.custody_receipt(unique_actor("sender"), "m1")
    holder.declare_queryable(key, lambda selector: b"answer")
    errors: list[str] = []

    assert wait_until(
        lambda: [s.payload for s in sender.get(key, timeout=0.5, errors=errors)] == [b"answer"] or errors,
        timeout=10.0,
    ), f"the get never crossed: {errors}"

    samples = sender.get(key, errors=errors)
    assert errors == []
    assert [(s.key, s.payload) for s in samples] == [(key, b"answer")]


def test_a_query_crosses_and_the_holder_implementation_answers(mixed) -> None:
    holder, sender = mixed
    keys = KeySpace()
    key = _feed_read_key(keys)
    holder.declare_query_handler(key, lambda selector, payload: [(key, b"answer")])
    errors: list[str] = []

    assert wait_until(
        lambda: [s.payload for s in sender.query(key, b"ask", timeout=0.5, errors=errors)] == [b"answer"] or errors,
        timeout=10.0,
    ), f"the query never crossed: {errors}"

    samples = sender.query(key, b"ask", errors=errors)
    assert errors == []
    assert [(s.key, s.payload) for s in samples] == [(key, b"answer")]


def test_a_liveliness_token_declared_on_one_implementation_is_seen_by_the_other(mixed) -> None:
    holder, sender = mixed
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    seen = Collector()
    sender.observe_liveliness(key, seen)
    token = holder.declare_liveliness(key)
    try:
        assert seen.wait(), "the token did not cross"

        assert [(s.key, s.payload, s.kind) for s in seen.items] == [(key, b"", "put")]
        assert wait_until(lambda: [s.key for s in sender.get_liveliness(key)] == [key], timeout=10.0)
    finally:
        token.close()

    assert seen.wait_for(2), "the token being dropped did not cross"
    assert seen.items[-1].kind == "delete"


def test_an_observer_on_one_implementation_sees_a_token_dropped_on_the_other(mixed) -> None:
    holder, sender = mixed
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    seen = Collector()
    sender.observe_liveliness(f"{keys.prefix}/liveliness/actor/*", seen, history=True)
    token = holder.declare_liveliness(key)
    try:
        assert seen.wait(), "the token did not cross"
    finally:
        token.close()

    assert seen.wait_for(2), "the drop did not cross"
    assert [(s.key, s.kind) for s in seen.items] == [(key, "put"), (key, "delete")]


def test_the_dialing_side_can_rebuild_onto_the_same_listener_across_implementations(mixed) -> None:
    holder, sender = mixed
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    holder.subscribe(keys.inbox_all(actor), seen)
    assert reach(sender, seen, keys, actor) is not None, "no publish crossed before the rebuild"
    endpoint = holder.config.listen[0]

    sender.reconfigure_connect((endpoint,))

    assert still_receives(sender, seen, keys, actor) is not None, "no publish crossed after the rebuild"


def test_the_listening_side_can_rebuild_and_the_other_implementation_keeps_receiving(mixed) -> None:
    holder, sender = mixed
    keys = KeySpace()
    actor = unique_actor("actor")
    seen = Collector()
    sender.subscribe(keys.inbox_all(actor), seen)
    assert reach(holder, seen, keys, actor) is not None, "no publish crossed before the rebuild"

    holder.reconfigure_connect((free_endpoint(),))

    assert still_receives(holder, seen, keys, actor) is not None, "no publish crossed after the rebuild"
