"""Parity of liveliness: ``declare_liveliness``, ``observe_liveliness``, ``get_liveliness``.

Decision record (file header; no inline comments by repository rule):
- Liveliness is where a subscriber sees the ``delete`` sample kind: the
  session port has no delete operation, and a token that is dropped reaches
  observers as a sample with kind ``delete`` and an empty payload.
- The expected values are the behaviour of the Python transport, measured
  through these fixtures before the assertions were written.
- An observer is made ready by an event, never by a delay: the token holder
  declares a probe token under the observer's key and the observer's own
  report of it proves the holder's session is registered with the peer. The
  observer is then reset before the token under test is declared, so an
  observer without history cannot miss that token.
- The wire contract gives ``get_liveliness`` the ``actor`` and ``mailbox``
  families only; ``daemon`` tokens can be declared and observed but not
  fetched. Each test uses a key the contract allows for its operation.
"""

from __future__ import annotations

from mobe.core.runtime.ports import KeySpace

from .support import SILENCE, Collector, unique_actor, wait_until


def _live(session, key: str) -> list[str]:
    return sorted(sample.key for sample in session.get_liveliness(key))


class Watcher:
    """An observer with a record the test reads. Readiness is ``settle`` below."""

    def __init__(self, peer, key: str, *, history: bool = True) -> None:
        self.key = key
        self.seen = Collector()
        self.registration = peer.observe_liveliness(key, self.seen, history=history)

    def kinds(self) -> list[str]:
        return [sample.kind for sample in self.seen.items]

    def close(self) -> None:
        self.registration.close()


def settle(owner, watchers: list[Watcher], *, probe_key: str | None = None) -> None:
    """Prove that the holder's tokens reach every watcher, then empty the records.

    The probe key must be covered by every watcher: it defaults to the key of
    the first one and is given only when that key does not cover the others,
    for example a watcher on one key next to a watcher on a wildcard. A probe
    token is declared under that key and dropped.
    Its two events reach every watcher that the peer knows about; waiting for
    both on every watcher before clearing leaves no event in flight, so what a
    test sees afterwards is only what it causes. One probe serves all the
    watchers of a test: a probe per watcher would be noise to the others.
    """

    probe_key = probe_key or watchers[0].key
    probe = owner.declare_liveliness(probe_key)
    probe.close()
    for watcher in watchers:
        assert watcher.seen.wait_for(2), (
            f"the observer of {watcher.key} received {watcher.kinds()} for the probe token: "
            "the holder's session is not registered with it"
        )
        assert watcher.kinds()[:2] == ["put", "delete"], watcher.kinds()
        watcher.seen.reset()


def test_a_declared_token_reaches_an_observer_as_a_put_sample(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    watcher = Watcher(peer, key)
    settle(owner, [watcher])

    token = owner.declare_liveliness(key)
    try:
        assert watcher.seen.wait(), "the observer never saw the token"
        assert [(s.key, s.payload, s.kind) for s in watcher.seen.items] == [(key, b"", "put")]
        assert isinstance(watcher.seen.items[0].generation, int)
    finally:
        token.close()
        watcher.close()


def test_dropping_a_token_reaches_the_observer_as_a_delete_sample(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    watcher = Watcher(peer, key)
    settle(owner, [watcher])

    token = owner.declare_liveliness(key)
    assert watcher.seen.wait(), "the observer never saw the token"
    token.close()

    assert watcher.seen.wait_for(2), "the observer never saw the token being dropped"
    assert [(s.key, s.payload, s.kind) for s in watcher.seen.items] == [
        (key, b"", "put"),
        (key, b"", "delete"),
    ]


def test_a_mailbox_announced_without_encoding_is_found(pair) -> None:
    owner, peer = pair
    encoded, raw = KeySpace().mailbox_liveliness_keys("living room")
    token = owner.declare_liveliness(raw)
    try:
        assert wait_until(lambda: _live(peer, raw) == [raw], timeout=10.0), _live(peer, raw)
        assert _live(peer, encoded) == []
    finally:
        token.close()


def test_get_liveliness_returns_a_live_token(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))

    token = owner.declare_liveliness(key)
    try:
        assert wait_until(lambda: _live(peer, key) == [key], timeout=10.0), _live(peer, key)
        samples = peer.get_liveliness(key)
        assert [(s.key, s.payload, s.kind) for s in samples] == [(key, b"", "put")]
    finally:
        token.close()


def test_get_liveliness_returns_nothing_for_a_key_with_no_token(pair) -> None:
    owner, peer = pair

    assert peer.get_liveliness(KeySpace().actor_liveliness(unique_actor("nobody"))) == []


def test_get_liveliness_stops_returning_a_token_once_it_is_dropped(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))

    token = owner.declare_liveliness(key)
    assert wait_until(lambda: _live(peer, key) == [key], timeout=10.0)
    token.close()

    assert wait_until(lambda: peer.get_liveliness(key) == [], timeout=10.0)


def test_an_observer_with_history_sees_a_token_declared_before_it(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    token = owner.declare_liveliness(key)
    try:
        assert wait_until(lambda: _live(peer, key) == [key], timeout=10.0)
        seen = Collector()
        observer = peer.observe_liveliness(key, seen, history=True)
        try:
            assert seen.wait(), "an observer with history did not see the existing token"
            assert [(s.key, s.payload, s.kind) for s in seen.items] == [(key, b"", "put")]
        finally:
            observer.close()
    finally:
        token.close()


def test_an_observer_without_history_does_not_see_a_token_declared_before_it(pair) -> None:
    """The observer watches every actor, so its probe can be another actor's token.

    With history the existing token would be replayed at declaration. Without
    history the observer is ready once it reported the probe (declared after
    it), and the test then checks that the older token never appeared.
    """

    owner, peer = pair
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    token = owner.declare_liveliness(key)
    try:
        assert wait_until(lambda: _live(peer, key) == [key], timeout=10.0)
        watcher = Watcher(peer, f"{keys.prefix}/liveliness/actor/*", history=False)
        settle(owner, [watcher], probe_key=keys.actor_liveliness(unique_actor("probe")))
        try:
            assert watcher.seen.items == [], "an observer without history saw an existing token"
            assert [s.key for s in peer.get_liveliness(key)] == [key], "the token is not live any more"

            fresh = keys.actor_liveliness(unique_actor("fresh"))
            fresh_token = owner.declare_liveliness(fresh)
            try:
                assert watcher.seen.wait(), "an observer without history did not see a new token"
                assert [(s.key, s.kind) for s in watcher.seen.items] == [(fresh, "put")]
            finally:
                fresh_token.close()
        finally:
            watcher.close()
    finally:
        token.close()


def test_a_wildcard_observer_sees_a_put_and_a_delete_for_each_token_under_it(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    wildcard = f"{keys.prefix}/liveliness/actor/*"
    watcher = Watcher(peer, wildcard)
    settle(owner, [watcher], probe_key=keys.actor_liveliness(unique_actor("probe")))
    tokens = {}
    try:
        for name in ("one", "two", "three"):
            key = keys.actor_liveliness(unique_actor(name))
            tokens[key] = owner.declare_liveliness(key)

        assert watcher.seen.wait_for(len(tokens)), f"received {watcher.kinds()}"
        assert sorted(s.key for s in watcher.seen.items) == sorted(tokens)
        assert set(watcher.kinds()) == {"put"}

        watcher.seen.reset()
        for token in tokens.values():
            token.close()

        assert watcher.seen.wait_for(len(tokens)), f"received {watcher.kinds()}"
        assert sorted(s.key for s in watcher.seen.items) == sorted(tokens)
        assert set(watcher.kinds()) == {"delete"}
    finally:
        for token in tokens.values():
            token.close()
        watcher.close()


def _a_token_declared_by_the_owner_is_known_to_the_peer(owner, peer, key: str) -> None:
    """Wait until the peer's own session reports ``key`` as live.

    A negative assertion on an observer is only worth something once the
    event it must not report has reached the peer's session. This is that
    premise for a token: the holder declared it and the peer can fetch it.
    """

    assert wait_until(lambda: _live(peer, key) == [key], timeout=10.0), _live(peer, key)


def test_a_wildcard_observer_ignores_tokens_of_another_family(pair) -> None:
    """A mailbox token is live on the peer and the actor observer stays silent.

    The silence is a bounded wait of ``SILENCE`` seconds after the token is
    known to the peer's session. It is the one shape of assertion in this file
    that no event can end: nothing is expected, so there is no arrival to
    wait for.
    """

    owner, peer = pair
    keys = KeySpace()
    watcher = Watcher(peer, f"{keys.prefix}/liveliness/actor/*")
    probe = keys.actor_liveliness(unique_actor("probe"))
    settle(owner, [watcher], probe_key=probe)
    try:
        mailbox = keys.mailbox_liveliness(unique_actor("node"))
        token = owner.declare_liveliness(mailbox)
        try:
            _a_token_declared_by_the_owner_is_known_to_the_peer(owner, peer, mailbox)
            assert not watcher.seen.wait(SILENCE), "an actor observer saw a mailbox token"
        finally:
            token.close()
    finally:
        watcher.close()


def test_each_of_two_observers_of_the_same_key_sees_the_token(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    first = Watcher(peer, key)
    second = Watcher(peer, key)
    settle(owner, [first, second])
    try:
        token = owner.declare_liveliness(key)
        try:
            assert first.seen.wait() and second.seen.wait(), "one of the observers missed the token"
            assert first.kinds() == second.kinds() == ["put"]
        finally:
            token.close()
    finally:
        second.close()
        first.close()


def test_an_observer_on_the_other_session_sees_the_same_events(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    local = Watcher(owner, key)
    remote = Watcher(peer, key)
    settle(owner, [local, remote])
    try:
        token = owner.declare_liveliness(key)
        assert local.seen.wait() and remote.seen.wait()
        token.close()
        assert local.seen.wait_for(2) and remote.seen.wait_for(2)
        assert local.kinds() == remote.kinds() == ["put", "delete"]
    finally:
        remote.close()
        local.close()


def test_closing_an_observer_stops_it_receiving_and_the_others_continue(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    closed = Watcher(peer, key)
    kept = Watcher(peer, key)
    settle(owner, [closed, kept])
    try:
        closed.close()
        token = owner.declare_liveliness(key)
        try:
            assert kept.seen.wait(), "the observer that stayed open saw nothing"
            assert kept.kinds() == ["put"]
            token.close()
            assert kept.seen.wait_for(2)
            assert not closed.seen.wait(SILENCE), "the closed observer still received"
        finally:
            token.close()
    finally:
        kept.close()
        closed.close()


def test_closing_an_observer_twice_is_harmless(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    key = keys.actor_liveliness(unique_actor("actor"))
    watcher = Watcher(peer, key)
    settle(owner, [watcher])

    witness = Watcher(peer, f"{keys.prefix}/liveliness/actor/*")
    settle(owner, [watcher, witness])

    watcher.close()
    watcher.close()

    token = owner.declare_liveliness(key)
    try:
        assert witness.seen.wait(), "the session stopped delivering liveliness after a double close"
        assert [(s.key, s.kind) for s in witness.seen.items] == [(key, "put")]
        token.close()
        assert witness.seen.wait_for(2), "the session stopped reporting drops after a double close"
        assert not watcher.seen.wait(SILENCE), "the closed observer still received"
    finally:
        token.close()
        witness.close()


def test_a_daemon_token_can_be_declared_and_observed(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    node = unique_actor("node")
    watcher = Watcher(peer, keys.daemon_liveliness_for_node(node))
    token = owner.declare_liveliness(keys.daemon_liveliness(node, "generation-1"))
    try:
        assert watcher.seen.wait(), "the observer never saw the daemon token"
        assert [(s.key, s.kind) for s in watcher.seen.items] == [
            (keys.daemon_liveliness(node, "generation-1"), "put")
        ]
    finally:
        token.close()
        watcher.close()


def test_two_generations_of_one_node_are_two_distinct_daemon_tokens(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    node = unique_actor("node")
    first_key = keys.daemon_liveliness(node, "generation-1")
    second_key = keys.daemon_liveliness(node, "generation-2")
    watcher = Watcher(peer, keys.daemon_liveliness_for_node(node))
    first = owner.declare_liveliness(first_key)
    second = owner.declare_liveliness(second_key)
    try:
        assert watcher.seen.wait_for(2), f"received {watcher.kinds()}"
        assert sorted(s.key for s in watcher.seen.items) == sorted([first_key, second_key])

        first.close()
        assert watcher.seen.wait_for(3), "dropping one generation was not reported"
        assert sorted(s.key for s in watcher.seen.items if s.kind == "delete") == [first_key]
        assert sorted(s.key for s in watcher.seen.items if s.kind == "put") == sorted([first_key, second_key])
    finally:
        second.close()
        first.close()
        watcher.close()


def test_a_mailbox_token_is_observed_and_fetched_like_an_actor_token(pair) -> None:
    owner, peer = pair
    keys = KeySpace()
    key = keys.mailbox_liveliness(unique_actor("node"))
    watcher = Watcher(peer, keys.mailbox_liveliness_all())
    settle(owner, [watcher], probe_key=keys.mailbox_liveliness(unique_actor("probe")))
    try:
        token = owner.declare_liveliness(key)
        try:
            assert watcher.seen.wait(), "the observer never saw the mailbox token"
            assert [(s.key, s.payload, s.kind) for s in watcher.seen.items] == [(key, b"", "put")]
            assert wait_until(lambda: _live(peer, keys.mailbox_liveliness_all()) == [key], timeout=10.0)
        finally:
            token.close()
    finally:
        watcher.close()
