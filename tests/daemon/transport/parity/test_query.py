"""Parity of ``get``, ``query``, ``declare_queryable`` and ``declare_query_handler``.

Decision record (file header; no inline comments by repository rule):
- The wire contract gives each operation its own key families
  (contract/transport-wire/families.json). A query handler is declared under a
  family that ``query`` accepts and a queryable under one that ``get`` accepts;
  the two sets do not overlap. So each query-handler test asks with ``query``
  on ``feed-read/*`` and each queryable test asks with ``get`` on
  ``custody-receipt/*/*``, as the product callers do. The product builds these
  keys from ``KeySpace.prefix`` and ``encode_identity``; the suite does the
  same instead of adding builders to product code.
- The expected values are the behaviour of the Python transport. Every
  product caller of ``declare_query_handler`` goes through the authority,
  which wraps the caller's function in a generator; the shapes below are the
  ones those callers return (a list, a tuple of pairs, a generator, nothing).
- A reply a handler could not produce reaches the asker as an error name in
  the ``errors`` list the caller passes in. Each test asserts both lists,
  samples and errors: an empty sample list alone says nothing.
- ``Responder.called`` is asserted wherever the handler must run. A handler
  the answering session never runs would otherwise pass as "answered nothing".
- Readiness is an event, never a delay: the declaration under test ran for a
  probe. A probe that timed out, or came back with an error, proves nothing.
- A handler receives the key without selector parameters (#1563), and a ``get``
  has no payload, so nothing in a request can mark it as a probe. A key is in
  ``_PROBING`` while it is probed instead: the recording wrapper answers, and
  neither records the probe nor runs the test's handler. ``get`` and ``query``
  return once every declaration has answered, so no probe is left when the key
  leaves the set, and none can be counted as a request (#2869). A probe that
  used up its time could still arrive, so it fails the test. Every request
  outside that phase is recorded: one request handled twice stays visible.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator

import pytest

from mobe.core.runtime.ports import KeySpace, TransportKeyRejected

from .support import unique_actor, wait_until

HANDLER_FAILED = "QUERY_HANDLER_FAILED"
PROBE_SECONDS = 30.0
_PROBING: set[str] = set()


def _handler_key() -> str:
    """A key of the ``feed-read`` family: allowed for ``query`` and for handlers."""

    keys = KeySpace()
    return f"{keys.prefix}/feed-read/{keys.encode_identity(unique_actor('device'))}"


def _queryable_key() -> str:
    """A key of the ``custody-receipt`` family: allowed for ``get`` and for queryables."""

    return KeySpace().custody_receipt(unique_actor("sender"), "m1")


class Responder:
    """One query declaration under test, with a record of how the peer used it."""

    def __init__(self, peer, owner, key: str, handler, *, queryable: bool, probe_key: str | None = None) -> None:
        self.key = key
        self.calls: list[tuple] = []
        self._owner = owner
        self._queryable = queryable
        self._probe_key = probe_key or key
        self._probed = threading.Event()

        def recording(*arguments):
            if arguments[0] in _PROBING:
                self._probed.set()
                return b"" if queryable else []
            self.calls.append(arguments)
            return handler(*arguments)

        if queryable:
            self.registration = peer.declare_queryable(key, recording)
        else:
            self.registration = peer.declare_query_handler(key, recording)

    @property
    def called(self) -> bool:
        return bool(self.calls)

    def ask(self, payload: bytes | None = b"", **options) -> tuple[list, list[str]]:
        """Ask the declared key."""

        return self.ask_key(self.key, payload, **options)

    def ask_key(self, key: str, payload: bytes | None = b"", **options) -> tuple[list, list[str]]:
        """Ask ``key`` as the product does: ``get`` for a queryable, ``query`` otherwise."""

        errors: list[str] = []
        if self._queryable:
            return self._owner.get(key, errors=errors, **options), errors
        return self._owner.query(key, payload, errors=errors, **options), errors

    def served(self) -> None:
        """Wait until the peer has run this declaration for one of its own probes.

        Another declaration of the same key can answer the probe too, so a reply
        is not the proof; the wrapper of this declaration having run is.
        """

        def processed() -> bool:
            started = time.monotonic()
            self.ask_key(self._probe_key, b"", timeout=PROBE_SECONDS, all_replies=True)
            assert time.monotonic() - started < 0.9 * PROBE_SECONDS, "a probe was not finished in time"
            return self._probed.is_set()

        _PROBING.add(self._probe_key)
        try:
            assert wait_until(processed, timeout=10.0), (
                "the answering session never processed a request for this declaration"
            )
        finally:
            _PROBING.discard(self._probe_key)

    def close(self) -> None:
        self.registration.close()


def _queryable(peer, owner, key: str, handler, *, probe_key: str | None = None) -> Responder:
    """Declare a single-value handler and wait until the peer serves its key.

    A wildcard declaration is asked through ``probe_key``, one concrete key it
    covers: the product never sends a get for a wildcard key.
    """

    responder = Responder(peer, owner, key, handler, queryable=True, probe_key=probe_key)
    responder.served()
    return responder


def _query_handler(peer, owner, key: str, handler) -> Responder:
    """Declare a many-value handler and wait until the peer serves its key."""

    responder = Responder(peer, owner, key, handler, queryable=False)
    responder.served()
    return responder


def _replies(samples) -> list[tuple[str, bytes]]:
    return [(sample.key, sample.payload) for sample in samples]


def ask(owner, key: str, payload: bytes | None = b"", **options) -> tuple[list, list[str]]:
    """Send a query for a key nobody in this test holds a Responder for."""

    errors: list[str] = []
    return owner.query(key, payload, errors=errors, **options), errors


def test_a_query_handler_that_returns_a_list_answers_the_query(pair) -> None:
    owner, peer = pair
    key = _handler_key()
    responder = _query_handler(peer, owner, key, lambda selector, payload: [(key, b"answer")])

    samples, errors = responder.ask(b"ask")

    assert errors == []
    assert _replies(samples) == [(key, b"answer")]
    assert responder.calls == [(key, b"ask")]


def test_a_query_handler_that_returns_a_tuple_of_pairs_answers_the_query(pair) -> None:
    owner, peer = pair
    key = _handler_key()
    responder = _query_handler(peer, owner, key, lambda selector, payload: ((key, b"only"),))

    samples, errors = responder.ask()

    assert errors == []
    assert _replies(samples) == [(key, b"only")]
    assert responder.called


def test_a_query_handler_that_is_a_generator_answers_every_item_in_order(pair) -> None:
    owner, peer = pair
    key = _handler_key()

    def handler(selector, payload) -> Iterator[tuple[str, bytes]]:
        yield key, b"one"
        yield key, b"two"

    responder = _query_handler(peer, owner, key, handler)

    samples, errors = responder.ask(all_replies=True)

    assert errors == []
    assert _replies(samples) == [(key, b"one"), (key, b"two")]
    assert responder.called


def test_a_query_handler_that_yields_nothing_answers_nothing_without_an_error(pair) -> None:
    owner, peer = pair
    key = _handler_key()

    def handler(selector, payload) -> Iterator[tuple[str, bytes]]:
        return
        yield

    responder = _query_handler(peer, owner, key, handler)

    samples, errors = responder.ask()

    assert errors == []
    assert samples == []
    assert responder.called


def test_a_query_handler_that_returns_none_answers_nothing_with_an_error(pair) -> None:
    owner, peer = pair
    key = _handler_key()

    def handler(selector, payload):
        return None

    responder = _query_handler(peer, owner, key, handler)

    samples, errors = responder.ask()

    assert HANDLER_FAILED in errors
    assert samples == []
    assert responder.called


def test_a_query_handler_that_raises_before_producing_anything_answers_with_an_error(pair) -> None:
    owner, peer = pair
    key = _handler_key()

    def handler(selector, payload) -> Iterator[tuple[str, bytes]]:
        raise ValueError("before anything is produced")
        yield

    responder = _query_handler(peer, owner, key, handler)

    samples, errors = responder.ask()

    assert HANDLER_FAILED in errors
    assert samples == []
    assert responder.called


def test_a_query_handler_that_fails_during_iteration_delivers_what_came_before_and_an_error(pair) -> None:
    owner, peer = pair
    key = _handler_key()

    def handler(selector, payload) -> Iterator[tuple[str, bytes]]:
        yield key, b"delivered"
        raise ValueError("during iteration")

    responder = _query_handler(peer, owner, key, handler)

    samples, errors = responder.ask(all_replies=True)

    assert HANDLER_FAILED in errors
    assert _replies(samples) == [(key, b"delivered")]
    assert responder.called


@pytest.mark.parametrize("value", [b"mutable", bytearray(b"mutable")], ids=["bytes", "bytearray"])
def test_a_query_handler_may_answer_bytes_and_bytearray_values(pair, value) -> None:
    owner, peer = pair
    key = _handler_key()
    responder = _query_handler(peer, owner, key, lambda selector, payload: [(key, value)])

    samples, errors = responder.ask(all_replies=True)

    assert errors == []
    assert _replies(samples) == [(key, b"mutable")]
    assert responder.called


def test_a_queryable_handler_that_returns_bytes_answers_the_get(pair) -> None:
    owner, peer = pair
    key = _queryable_key()
    responder = _queryable(peer, owner, key, lambda selector: b"answer")

    samples, errors = responder.ask()

    assert errors == []
    assert [(s.key, s.payload, s.kind) for s in samples] == [(key, b"answer", "put")]
    assert responder.calls == [(key,)]


def test_a_queryable_handler_that_returns_none_answers_nothing_without_an_error(pair) -> None:
    owner, peer = pair
    key = _queryable_key()
    responder = _queryable(peer, owner, key, lambda selector: None)

    samples, errors = responder.ask()

    assert errors == []
    assert samples == []
    assert responder.called


def test_a_queryable_handler_that_raises_answers_nothing_and_reports_the_failure(pair) -> None:
    owner, peer = pair
    key = _queryable_key()

    def broken(selector):
        raise ValueError("single-value handler failure")

    responder = _queryable(peer, owner, key, broken)

    samples, errors = responder.ask()

    assert HANDLER_FAILED in errors
    assert samples == []
    assert responder.called


@pytest.mark.parametrize("value", [b"mutable", bytearray(b"mutable")], ids=["bytes", "bytearray"])
def test_a_queryable_handler_may_answer_bytes_and_bytearray_values(pair, value) -> None:
    owner, peer = pair
    key = _queryable_key()
    responder = _queryable(peer, owner, key, lambda selector: value)

    samples, errors = responder.ask()

    assert errors == []
    assert _replies(samples) == [(key, b"mutable")]
    assert responder.called


def test_a_wildcard_queryable_declaration_serves_each_key_under_it(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    sender = unique_actor("sender")
    asked = [keys.custody_receipt(sender, name) for name in ("a", "b", "nested/c")]
    responder = _queryable(
        peer, owner, keys.custody_receipt_any(), lambda selector: selector.encode(), probe_key=asked[0]
    )

    answers = [responder.ask_key(key) for key in asked]

    assert all(errors == [] for _, errors in answers)
    assert [_replies(samples) for samples, _ in answers] == [[(key, key.encode())] for key in asked]


def test_many_replies_are_all_delivered_when_all_replies_is_set(pair) -> None:
    owner, peer = pair
    key = _handler_key()
    expected = [index.to_bytes(2, "big") for index in range(64)]
    _query_handler(peer, owner, key, lambda selector, payload: [(key, item) for item in expected])

    samples, errors = ask(owner, key, all_replies=True)

    assert errors == []
    assert sorted(s.payload for s in samples) == sorted(expected)


def test_without_all_replies_exactly_one_reply_of_each_handler_is_delivered(pair) -> None:
    owner, peer = pair
    key = _handler_key()
    _query_handler(peer, owner, key, lambda selector, payload: [(key, b"first"), (key, b"second")])

    samples, errors = ask(owner, key)

    assert errors == []
    assert len(samples) == 1
    assert samples[0].key == key
    assert samples[0].payload in (b"first", b"second")


def test_two_query_handlers_of_the_same_key_are_both_answered_with_all_replies(pair) -> None:
    owner, peer = pair
    key = _handler_key()
    first = _query_handler(peer, owner, key, lambda selector, payload: [(key, b"first")])
    second = _query_handler(peer, owner, key, lambda selector, payload: [(key, b"second")])
    first.calls.clear()
    second.calls.clear()

    samples, errors = ask(owner, key, all_replies=True)

    assert errors == []
    assert sorted(s.payload for s in samples) == [b"first", b"second"]
    assert first.called and second.called


def test_the_query_payload_reaches_the_handler_unchanged(pair) -> None:
    owner, peer = pair
    key = _handler_key()
    large = bytes(range(256)) * 1024
    seen: list[object] = []

    def handler(selector, payload):
        seen.append(payload)
        return [(key, b"ok")]

    responder = _query_handler(peer, owner, key, handler)
    seen.clear()

    for payload in (b"", b"small", large):
        samples, errors = responder.ask(payload)
        assert errors == []
        assert _replies(samples) == [(key, b"ok")]

    assert [bytes(item) for item in seen] == [b"", b"small", large]


def test_a_query_whose_payload_is_none_is_rejected_before_any_io(listener) -> None:
    """``query`` takes bytes; a request without a payload is a ``get``."""

    with pytest.raises(TypeError):
        listener.query(_handler_key(), None)


def test_a_query_whose_payload_is_not_bytes_is_rejected_before_any_io(listener) -> None:
    with pytest.raises(TypeError):
        listener.query(_handler_key(), "not bytes")


@pytest.mark.parametrize("parameters", ["", "?offset=5&limit=2"])
def test_a_query_handler_receives_the_key_without_parameters(pair, parameters) -> None:
    owner, peer = pair
    key = _handler_key()
    seen: list[str] = []

    def handler(received, payload):
        seen.append(received)
        return [(key, b"ok")]

    responder = _query_handler(peer, owner, key, handler)
    seen.clear()

    samples, errors = responder.ask_key(f"{key}{parameters}", b"")

    assert errors == []
    assert _replies(samples) == [(key, b"ok")]
    assert seen == [key]


@pytest.mark.parametrize("parameters", ["", "?offset=5&limit=2"])
def test_a_queryable_receives_the_key_without_parameters(pair, parameters) -> None:
    owner, peer = pair
    key = _queryable_key()
    seen: list[str] = []

    def handler(received):
        seen.append(received)
        return b"ok"

    responder = _queryable(peer, owner, key, handler)
    seen.clear()

    samples, errors = responder.ask_key(f"{key}{parameters}")

    assert errors == []
    assert _replies(samples) == [(key, b"ok")]
    assert seen == [key]


def test_a_query_for_a_key_nobody_declares_returns_no_samples_and_no_errors(pair) -> None:
    owner, peer = pair

    samples, errors = ask(owner, _handler_key(), timeout=0.3)

    assert samples == []
    assert errors == []


def test_a_get_for_a_key_nobody_serves_returns_no_samples(pair) -> None:
    owner, peer = pair

    assert owner.get(_queryable_key(), timeout=0.3) == []


def test_a_wildcard_query_handler_declaration_serves_each_key_under_it(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    devices = [keys.encode_identity(unique_actor("device")) for _ in range(2)]
    asked = [f"{keys.prefix}/feed-read/{device}" for device in devices]
    responder = Responder(
        peer, owner, f"{keys.prefix}/feed-read/*", lambda selector, payload: [(selector, selector.encode())],
        queryable=False, probe_key=asked[0],
    )
    responder.served()

    answers = [responder.ask_key(key, b"") for key in asked]

    assert all(errors == [] for _, errors in answers)
    assert [_replies(samples) for samples, _ in answers] == [[(key, key.encode())] for key in asked]
    assert len(responder.calls) == len(asked)


def test_a_get_passes_only_the_selector_to_a_queryable_handler(pair) -> None:
    owner, peer = pair
    key = _queryable_key()
    seen: list[object] = []

    def handler(selector):
        seen.append(selector)
        return b"stored"

    responder = _queryable(peer, owner, key, handler)
    seen.clear()

    samples, errors = responder.ask()

    assert errors == []
    assert _replies(samples) == [(key, b"stored")]
    assert seen == [key]


def test_closing_a_queryable_declaration_stops_it_answering(pair) -> None:
    owner, peer = pair
    key = _queryable_key()
    closed = _queryable(peer, owner, key, lambda selector: b"closed")

    closed.close()
    samples, errors = closed.ask()

    assert samples == []
    assert errors == []
    assert not closed.called


def test_closing_one_of_two_queryable_declarations_leaves_the_other_answering(pair) -> None:
    owner, peer = pair
    key = _queryable_key()
    closed = _queryable(peer, owner, key, lambda selector: b"closed")
    kept = _queryable(peer, owner, key, lambda selector: b"kept")
    closed.calls.clear()
    kept.calls.clear()

    closed.close()
    samples, errors = kept.ask()

    assert errors == []
    assert _replies(samples) == [(key, b"kept")]
    assert kept.called
    assert not closed.called


def test_closing_one_of_two_query_handlers_leaves_the_other_answering(pair) -> None:
    owner, peer = pair
    key = _handler_key()
    closed = _query_handler(peer, owner, key, lambda selector, payload: [(key, b"closed")])
    kept = _query_handler(peer, owner, key, lambda selector, payload: [(key, b"kept")])
    closed.calls.clear()
    kept.calls.clear()

    closed.close()
    samples, errors = ask(owner, key, all_replies=True)

    assert errors == []
    assert _replies(samples) == [(key, b"kept")]
    assert kept.called
    assert not closed.called


def test_closing_a_queryable_declaration_twice_is_harmless(pair) -> None:
    owner, peer = pair
    key = _queryable_key()
    responder = _queryable(peer, owner, key, lambda selector: b"answer")

    responder.close()
    responder.close()
    samples, errors = responder.ask()

    assert samples == []
    assert errors == []


def test_the_queryable_handler_is_run_again_for_each_get(pair) -> None:
    owner, peer = pair
    key = _queryable_key()
    served: list[bytes] = []
    answers = [b"first", b"second", b"third"]

    def handler(selector):
        answer = answers[len(served)]
        served.append(answer)
        return answer

    responder = _queryable(peer, owner, key, handler)
    served.clear()

    results = [responder.ask() for _ in answers]

    assert all(errors == [] for _, errors in results)
    assert [_replies(samples) for samples, _ in results] == [[(key, answer)] for answer in answers]
    assert served == answers


BLOCKED_WAIT = 30.0
"""How long a parked handler waits for the test to release it."""


def _blocked_handler(answer, started: threading.Event, release: threading.Event, state: list[bytes]):
    """A handler that parks its first request until the test releases it.

    ``started`` is set inside the handler, which is the event that proves the
    request is there. The readiness probe of ``Responder.served`` never gets
    here.
    """

    def handler(*arguments):
        first = not started.is_set()
        state.append(b"first" if first else b"later")
        if first:
            started.set()
            assert release.wait(BLOCKED_WAIT), "the test never released the parked handler"
        return answer()

    return handler


def _park_in_handler(send, started: threading.Event, release: threading.Event):
    """Send, in a thread, the request that parks the handler; wait until it is there.

    Returns the thread's result box and the thread. The caller releases the
    handler in a ``finally`` and joins the thread.
    """

    outcome: list[object] = []
    worker = threading.Thread(target=lambda: outcome.append(send()))
    worker.start()
    try:
        assert started.wait(10), "the request never reached the handler"
    except BaseException:
        release.set()
        worker.join(30)
        raise
    return outcome, worker


def _answered_while_first_is_still_blocked(later, release: threading.Event):
    """Run ``later`` in a thread; it must finish while the parked handler is still parked.

    The first request is in its handler and ``release`` is not set. A transport
    that serves one request at a time cannot answer ``later`` until the parked
    handler returns, so ``later`` would wait here for the release that only
    comes after this function has returned.
    """

    outcome: list[object] = []
    worker = threading.Thread(target=lambda: outcome.append(later()))
    worker.start()
    worker.join(3.0)
    try:
        assert not worker.is_alive(), (
            "the second request did not answer while the first was still in its handler: "
            "requests to this session are served one at a time"
        )
        assert not release.is_set()
        return outcome[0]
    finally:
        if worker.is_alive():
            worker.join(30)


def test_a_get_sent_while_another_is_waiting_inside_its_handler_is_answered(pair) -> None:
    owner, peer = pair
    key = _queryable_key()
    started, release, state = threading.Event(), threading.Event(), []
    responder = _queryable(
        peer, owner, key, _blocked_handler(lambda: b"answer", started, release, state)
    )
    try:
        outcome, worker = _park_in_handler(lambda: owner.get(key, timeout=20.0), started, release)

        def later_get():
            later_errors: list[str] = []
            return owner.get(key, timeout=20.0, errors=later_errors), later_errors

        later_samples, later_errors = _answered_while_first_is_still_blocked(later_get, release)
    finally:
        release.set()
        worker.join(30)
        responder.close()

    assert not worker.is_alive()
    assert later_errors == []
    assert _replies(later_samples) == [(key, b"answer")]
    assert _replies(outcome[0]) == [(key, b"answer")]
    assert state[:1] == [b"first"]
    assert b"later" in state


def test_a_query_sent_while_another_is_waiting_inside_its_handler_is_answered(pair) -> None:
    owner, peer = pair
    key = _handler_key()
    started, release, state = threading.Event(), threading.Event(), []
    responder = _query_handler(
        peer, owner, key, _blocked_handler(lambda: [(key, b"answer")], started, release, state)
    )
    try:
        outcome, worker = _park_in_handler(lambda: ask(owner, key, b"first", timeout=20.0), started, release)
        later = _answered_while_first_is_still_blocked(
            lambda: ask(owner, key, b"later", timeout=20.0), release
        )
    finally:
        release.set()
        worker.join(30)
        responder.close()

    assert not worker.is_alive()
    assert later[1] == []
    assert _replies(later[0]) == [(key, b"answer")]
    assert _replies(outcome[0][0]) == [(key, b"answer")]
    assert outcome[0][1] == []


def test_a_query_may_be_sent_from_several_threads_at_once(pair) -> None:
    owner, peer = pair
    key = _handler_key()
    threads, per_thread = 4, 10
    _query_handler(peer, owner, key, lambda selector, payload: [(key, payload)])
    results: dict[int, list[bytes]] = {index: [] for index in range(threads)}
    failures: list[BaseException] = []

    def run(thread_index: int) -> None:
        try:
            for index in range(per_thread):
                samples, errors = ask(owner, key, f"{thread_index}:{index}".encode())
                if errors:
                    failures.append(RuntimeError(f"query {thread_index}:{index} returned {errors}"))
                results[thread_index].extend(sample.payload for sample in samples)
        except BaseException as error:
            failures.append(error)

    workers = [threading.Thread(target=run, args=(index,)) for index in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)

    assert not any(worker.is_alive() for worker in workers)
    assert failures == []
    for index in range(threads):
        assert sorted(results[index]) == sorted(f"{index}:{item}".encode() for item in range(per_thread))


def _misused_key_cases(session, keys: KeySpace) -> dict[str, Callable[[], object]]:
    """Operations on keys outside the families the wire contract gives them.

    Each key is a product key or a key shape the Python transport accepts,
    used with an operation whose families do not cover it. The Python
    transport does not check families and accepts all of them; the Rust
    transport enforces the allow-list and raises TransportKeyRejected. The
    zenoh-rust lead accepted that difference (parity-rulings.md, 5a), so the
    test states each side. No product caller uses any of these shapes.
    """

    custody = keys.custody_receipt("sender", "m1")
    feed = f"{keys.prefix}/feed-read/device"
    def answer(selector):
        return b"x"

    def sample(_sample) -> None:
        return None

    def many(selector, payload):
        return [(custody, b"x")]

    return {
        "query on a family only get accepts": lambda: session.query(custody, b"", timeout=0.3),
        "get on a family only query accepts": lambda: session.get(feed, timeout=0.3),
        "queryable on a family only query handlers accept": lambda: session.declare_queryable(feed, answer),
        "query handler on a family only queryables accept": lambda: session.declare_query_handler(custody, many),
        "put on a key outside every product family": lambda: session.put("mobe-warmup/x", b""),
        "subscribe to a key outside every product family": lambda: session.subscribe("mobe-warmup/**", sample),
        "subscribe to the inbox family without its actor segment": lambda: session.subscribe(
            f"{keys.prefix}/inbox/**", sample
        ),
        "put with a wildcard key": lambda: session.put(keys.inbox_all("actor"), b""),
    }


MISUSED_KEYS = [
    "query on a family only get accepts",
    "get on a family only query accepts",
    "queryable on a family only query handlers accept",
    "query handler on a family only queryables accept",
    "put on a key outside every product family",
    "subscribe to a key outside every product family",
    "subscribe to the inbox family without its actor segment",
    "put with a wildcard key",
]


def _release(result: object) -> None:
    close = getattr(result, "close", None)
    if close is not None:
        close()


@pytest.mark.parametrize("case", MISUSED_KEYS)
def test_a_key_outside_the_operation_s_families_is_accepted_on_python_and_rejected_on_rust(listener, impl: str, case: str) -> None:
    """Accepted difference (parity-rulings.md, 5a), stated for each implementation.

    The contract gives each operation its own key families. The Python
    transport does not enforce them; the Rust transport does, as the purpose
    of its allow-list. Every case here was checked to lie outside the
    families of the operation used, and to have no product caller.
    """

    operation = _misused_key_cases(listener, KeySpace())[case]

    if impl == "python":
        _release(operation())
        return
    with pytest.raises(TransportKeyRejected):
        operation()


def test_an_empty_key_is_refused_by_both_transports(listener, impl: str) -> None:
    """Accepted difference (parity-rulings.md, 5b): both refuse, with different types.

    The Python transport lets the binding refuse the key and raises ZError;
    the Rust transport checks the key first and raises TransportKeyRejected.
    Neither transport sends anything for an empty key.
    """

    if impl == "rust":
        with pytest.raises(TransportKeyRejected):
            listener.query("", b"", timeout=0.3)
    else:
        with pytest.raises(Exception) as refused:
            listener.query("", b"", timeout=0.3)
        assert type(refused.value).__name__ == "ZError"
