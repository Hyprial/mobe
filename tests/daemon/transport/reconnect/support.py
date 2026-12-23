"""Shared parts of the real-fault reconnect suite: a pair of sessions with every
kind of declaration, and the proofs that each declaration works.

Decision record (file header; no inline comments by repository rule):
- Every key is built with KeySpace, so each operation uses a key family that
  contract/transport-wire/families.json allows for it. The Rust transport
  rejects keys outside those families; a test with a hand-written key would
  measure the key allowlist, not transport behaviour. A queryable is declared
  under ``custody-receipt`` and asked with ``get``; a query handler is declared
  under ``feed-read`` and asked with ``query``.
- The transport under test dials and the peer listens, so a relay can sit on
  the path: ``Pair.open`` takes the endpoint the transport dials and the port
  the peer listens on.
- No assertion is made on the first publish after a declaration: a
  declaration is in effect on the other session only once the link has carried
  it. Every proof is polled with a deadline, and a proof that needs a token
  uses a token declared for that proof alone.
- An observer that does not ask for history hears only tokens declared after
  it is in place on the session that declares them, and it is in place there
  only once the link has carried it. So each observer is proved installed by a
  probe token from the other side before the pair is used, and after a fault
  the proof for an observer is a new token from the other side, whether or not
  its session was replaced.
- Every message a proof waits for has a payload no earlier call used, so a
  sample from before a fault cannot pass a check made after it.
- ``report`` prints what the transport says about its session, and first
  asserts and prints which implementation is really running: the numbers
  that tell a reopen (generation up by one, each rebuild hook once) from a
  link that zenoh healed itself (all unchanged) are the evidence of which
  mechanism healed a fault, and they are meaningless if the implementation
  is not the one the test was parameterised with.
- The hooks record the order they ran in, not only how often, so the hook
  test can tell "never ran" from "ran twice" or "ran backwards".
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from contextlib import contextmanager

from mobe.core.runtime.ports import KeySpace, TransportSample

from .conftest import LEASE_MS, open_session
from .relay import endpoint, free_port

READY_SECONDS = 30.0
ANSWER_SECONDS = 2.0
SILENCE_SECONDS = 2.0
POLL_SECONDS = 0.02


def unique(label: str) -> bytes:
    return f"{label}-{time.time_ns():x}".encode()


def unique_name(prefix: str) -> str:
    return f"{prefix}.{time.time_ns():x}"


class Collector:
    """A subscriber callback that lets a test wait for samples to arrive."""

    def __init__(self) -> None:
        self.items: list[TransportSample] = []
        self._condition = threading.Condition()

    def __call__(self, sample: TransportSample) -> None:
        with self._condition:
            self.items.append(sample)
            self._condition.notify_all()

    def holds(self, payload: bytes) -> bool:
        with self._condition:
            return any(sample.payload == payload for sample in self.items)

    def holds_key(self, key: str, *, kind: str = "put") -> bool:
        with self._condition:
            return any(sample.key == key and sample.kind == kind for sample in self.items)

    def wait_for_key(self, key: str, *, timeout: float = ANSWER_SECONDS) -> bool:
        deadline = time.monotonic() + timeout
        with self._condition:
            while not self.holds_key(key):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    def wait_for_payload(self, payload: bytes, *, timeout: float = ANSWER_SECONDS) -> bool:
        deadline = time.monotonic() + timeout
        with self._condition:
            while not self.holds(payload):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True


@contextmanager
def closing(resource):
    """Enter a resource with a ``close`` method into an ExitStack."""

    try:
        yield resource
    finally:
        resource.close()


def wait_until(check: Callable[[], bool], *, timeout: float = READY_SECONDS) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        if check():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS)


class Hooks:
    """How often each rebuild hook of the transport ran, and in which order."""

    def __init__(self) -> None:
        self.before = 0
        self.after = 0
        self._order: list[str] = []
        self._guard = threading.Lock()

    def ran_before(self) -> None:
        with self._guard:
            self.before += 1
            self._order.append("before")

    def ran_after(self) -> None:
        with self._guard:
            self.after += 1
            self._order.append("after")

    def counts(self) -> tuple[int, int]:
        with self._guard:
            return self.before, self.after

    def order(self) -> list[str]:
        with self._guard:
            return list(self._order)


class Pair:
    """The transport under test, which dials, and a peer that listens."""

    def __init__(self, impl: str, *, dial: str, target: int, listen: tuple[str, ...] = ()) -> None:
        keys = KeySpace()
        self.impl = impl
        self.keys = keys
        self.actor = unique_name("transport")
        self.peer_actor = unique_name("peer")
        self.inbox_all = keys.inbox_all(self.actor)
        self.peer_inbox_all = keys.inbox_all(self.peer_actor)
        self.inbox = keys.inbox(self.actor, "message")
        self.peer_inbox = keys.inbox(self.peer_actor, "message")
        self.receipt = keys.custody_receipt(unique_name("sender"), "message")
        self.feed = f"{keys.prefix}/feed-read/{keys.encode_identity(unique_name('device'))}"
        self.token = keys.actor_liveliness(unique_name("actor"))
        self.tokens = f"{keys.prefix}/liveliness/actor/*"
        self.hooks = Hooks()
        self.peer = open_session(impl, listen=(endpoint(target),))
        try:
            self.transport = open_session(impl, connect=(dial,), listen=listen)
        except BaseException:
            self.peer.close()
            raise
        self.to_transport = Collector()
        self.to_peer = Collector()
        self.seen_by_transport = Collector()
        self.seen_by_peer = Collector()
        self._registrations: list[object] = []
        self._unhook: list[Callable[[], None]] = []
        try:
            self._declare()
        except BaseException:
            self.close()
            raise

    def _declare(self) -> None:
        transport, peer = self.transport, self.peer
        self._unhook.append(transport.on_rebuild(self.hooks.ran_before))
        self._unhook.append(transport.on_rebuild_complete(self.hooks.ran_after))
        self._registrations.extend(
            [
                transport.subscribe(self.inbox_all, self.to_transport),
                transport.declare_queryable(self.receipt, lambda key: b"receipt"),
                transport.declare_query_handler(self.feed, lambda key, payload: [(key, b"feed")]),
                transport.observe_liveliness(self.tokens, self.seen_by_transport, history=False),
                peer.subscribe(self.peer_inbox_all, self.to_peer),
                peer.observe_liveliness(self.tokens, self.seen_by_peer, history=False),
            ]
        )
        probe_key = self.keys.actor_liveliness(unique_name("probe"))
        probe = transport.declare_liveliness(probe_key)
        try:
            assert self.seen_by_peer.wait_for_key(probe_key, timeout=READY_SECONDS), (
                "the observer on the peer never saw a probe token of the transport; "
                "the pair cannot be set up"
            )
        finally:
            probe.close()
        self.seen_by_peer.items.clear()
        probe_key = self.keys.actor_liveliness(unique_name("probe"))
        probe = peer.declare_liveliness(probe_key)
        try:
            assert self.seen_by_transport.wait_for_key(probe_key, timeout=READY_SECONDS), (
                "the observer on the transport never saw a probe token of the peer; "
                "the pair cannot be set up"
            )
        finally:
            probe.close()
        self.seen_by_transport.items.clear()
        self._registrations.extend(
            [
                transport.declare_liveliness(self.token),
                peer.declare_liveliness(self.peer_token()),
            ]
        )

    def peer_token(self) -> str:
        return self.keys.actor_liveliness(self.peer_actor)

    @classmethod
    def through_relay(cls, impl: str, relay) -> Pair:
        """The transport dials the relay and the peer listens where the relay dials."""

        return cls(impl, dial=relay.endpoint(), target=relay.target_port)

    def close(self) -> None:
        for unhook in reversed(self._unhook):
            unhook()
        self._unhook.clear()
        for registration in reversed(self._registrations):
            registration.close()
        self._registrations.clear()
        self.transport.close()
        self.peer.close()

    def health(self) -> dict[str, object]:
        return self.transport.session_health()

    def report(self, stage: str) -> None:
        """Print what the transport says about its session."""

        health = self.health()
        before, after = self.hooks.counts()
        counters = health.get("counters")
        link_delete = counters.get("zenoh_link_delete") if isinstance(counters, dict) else None
        reported = self.transport.transport_info()["impl"]
        assert reported == self.impl, f"the pair runs {reported}, not {self.impl}"
        print(
            f"  {stage}: impl={reported} generation={health.get('generation')} "
            f"state={health.get('state')} "
            f"recoveryAttempts={health.get('recoveryAttempts')} before_hook={before} "
            f"after_hook={after} zenoh_link_delete={link_delete}",
            flush=True,
        )

    def proof(self, label: str, holds: Callable[[], bool]) -> bool:
        started = time.monotonic()
        held = wait_until(holds, timeout=READY_SECONDS)
        if held:
            print(f"  {label}: holds after {(time.monotonic() - started) * 1000:.0f} ms", flush=True)
        else:
            print(f"  {label}: DID NOT hold within {READY_SECONDS:.0f}s", flush=True)
        return held

    def message_to_transport(self, stage: str) -> bool:
        """The peer publishes to the transport's inbox until its subscription holds it."""

        payload = unique(f"{stage}-peer-to-transport")
        label = f"{stage}: the subscription on the transport receives a new message"
        return self.proof(label, lambda: self._arrived(self.peer.put, self.inbox, payload, self.to_transport))

    def message_to_peer(self, stage: str) -> bool:
        """The transport publishes to the peer's inbox until its subscription holds it."""

        payload = unique(f"{stage}-transport-to-peer")
        label = f"{stage}: the subscription on the peer receives a new message"
        return self.proof(
            label,
            lambda: self._arrived(self.transport.put, self.peer_inbox, payload, self.to_peer),
        )

    @staticmethod
    def _arrived(put, key: str, payload: bytes, seen: Collector) -> bool:
        put(key, payload)
        return seen.holds(payload)

    def messages_both_ways(self, stage: str) -> list[bool]:
        return [self.message_to_transport(stage), self.message_to_peer(stage)]

    def queries(self, stage: str) -> list[bool]:
        label = f"{stage}: the queryable on the transport answers the peer"
        queryable = self.proof(
            label,
            lambda: [sample.payload for sample in self.peer.get(self.receipt, timeout=ANSWER_SECONDS)]
            == [b"receipt"],
        )
        label = f"{stage}: the query handler on the transport answers the peer"
        handler = self.proof(
            label,
            lambda: [sample.payload for sample in self.peer.query(self.feed, b"ask", timeout=ANSWER_SECONDS)]
            == [b"feed"],
        )
        return [queryable, handler]

    def token_is_queried(self, stage: str) -> bool:
        label = f"{stage}: the liveliness token on the transport is seen by the peer"
        return self.proof(
            label,
            lambda: [sample.key for sample in self.peer.get_liveliness(self.token, timeout=ANSWER_SECONDS)]
            == [self.token],
        )

    def observer_on_transport_sees_new_peer_token(self, stage: str) -> bool:
        label = f"{stage}: the liveliness observer on the transport sees a token the peer declares now"
        key = self.keys.actor_liveliness(unique_name("peer-token"))
        token = self.peer.declare_liveliness(key)
        try:
            return self.proof(label, lambda: self.seen_by_transport.holds_key(key))
        finally:
            token.close()

    def observer_on_peer_sees_new_transport_token(self, stage: str) -> bool:
        label = f"{stage}: the liveliness observer on the peer sees a token the transport declares now"
        key = self.keys.actor_liveliness(unique_name("transport-token"))
        token = self.transport.declare_liveliness(key)
        try:
            return self.proof(label, lambda: self.seen_by_peer.holds_key(key))
        finally:
            token.close()

    def every_proof(self, stage: str) -> list[bool]:
        """Every declaration proved, each with something that crosses the link now."""

        held = self.messages_both_ways(stage)
        held.extend(self.queries(stage))
        held.append(self.token_is_queried(stage))
        held.append(self.observer_on_transport_sees_new_peer_token(stage))
        held.append(self.observer_on_peer_sees_new_transport_token(stage))
        return held

    def silent_both_ways(self, stage: str) -> list[bool]:
        """One message published from each side; whether neither reached the other side.

        Each is published once, to the same key the proof of a working
        subscription publishes to, and given ``SILENCE_SECONDS``: on the
        loopback between two linked sessions a message arrives within
        milliseconds. The wait of the second message overlaps that of the
        first, so both are watched for the whole time.
        """

        to_transport = unique(f"{stage}-peer-to-transport")
        self.peer.put(self.inbox, to_transport)
        to_peer = unique(f"{stage}-transport-to-peer")
        self.transport.put(self.peer_inbox, to_peer)
        deadline = time.monotonic() + SILENCE_SECONDS
        silent_to_transport = not self.to_transport.wait_for_payload(to_transport, timeout=SILENCE_SECONDS)
        silent_to_peer = not self.to_peer.wait_for_payload(
            to_peer, timeout=max(0.0, deadline - time.monotonic())
        )
        print(
            f"  {stage}: peer to transport arrived={not silent_to_transport} "
            f"transport to peer arrived={not silent_to_peer}",
            flush=True,
        )
        return [silent_to_transport, silent_to_peer]

def snapshot_text(stage: str, snapshot) -> str:
    return (
        f"  the relay {stage}: connections={snapshot.connections} open={snapshot.open} "
        f"to the listening side={snapshot.to_listening} bytes, from it={snapshot.from_listening} "
        f"bytes, discarded={snapshot.discarded} bytes"
    )


__all__ = [
    "ANSWER_SECONDS",
    "LEASE_MS",
    "READY_SECONDS",
    "SILENCE_SECONDS",
    "Collector",
    "Hooks",
    "Pair",
    "KeySpace",
    "closing",
    "free_port",
    "snapshot_text",
    "unique",
    "unique_name",
    "wait_until",
]

