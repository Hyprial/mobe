"""A rebuild restores remote recipients omitted by liveliness history replay.

The outbound daemon gates delivery on actor presence.  If a rebuilt transport
misses an already-live remote token, a durable message remains in the outbox
with zero attempts even though the remote node is reachable.  The directory
must recheck presence after replay completes and make that recipient visible
again without requiring a new remote PUT.
"""

from __future__ import annotations

import json
from unittest.mock import Mock

from mobe.core.app.actor_custody import standalone_actor_host_registry

import time
from types import SimpleNamespace

import pytest

from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    DeliveryLifecycle,
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
    RecipientWakeCoordinator,
)
from mobe.core.domain.messaging.inbox.contracts.ports import (
    BoolMutationCompleted,
    WakeOutboxRecipientCommand,
)
from mobe.core.domain.messaging.inbox.links.io import CorrelatedInboxEventRouter
from mobe.core.domain.messaging.inbox.links.zenoh_link import ZenohDeliveryTransport
from mobe.kernel import PortAdmission
from mobe.core.edge.adapters.transport.transport import (
    KeySpace,
    LivelinessDirectory,
    TransportSample,
)
from mobe.core.edge.adapters.transport.transport.presence import directory as presence_module
from tests.daemon.inbox.authority.full_writer.support import _Events
from tests.support.actor_hosts import new_actor_host


RECIPIENT = "agent:owner:node-b:worker"


class Session:
    """Controllable transport seam for session rebuilds."""

    def __init__(self) -> None:
        self.generation = 1
        self.callbacks_complete = True
        self.live: set[str] = set()
        self.observers = []
        self.rebuild_hooks = []
        self.complete_hooks = []
        self.calls: list[tuple[str, float]] = []
        self.query_error: Exception | None = None

    def projection(self):
        return SimpleNamespace(
            generation=self.generation,
            closed=False,
            callbacks_complete=self.callbacks_complete,
        )

    def on_rebuild(self, callback):
        self.rebuild_hooks.append(callback)
        return lambda: self.rebuild_hooks.remove(callback)

    def on_rebuild_complete(self, callback):
        self.complete_hooks.append(callback)
        return lambda: self.complete_hooks.remove(callback)

    def observe_liveliness(self, key, callback, *, history=True):
        self.observers.append((key, callback))
        return SimpleNamespace(close=lambda: self.observers.remove((key, callback)))

    def get_liveliness(self, key, *, timeout=1.0):
        self.calls.append((key, timeout))
        if self.query_error is not None:
            raise self.query_error
        return [TransportSample(key, b"")] if key in self.live else []

    def sample(self, actor: str, kind: str = "put") -> TransportSample:
        return TransportSample(
            KeySpace().actor_liveliness(actor), b"", kind, self.generation
        )

    def put(self, directory: LivelinessDirectory, actor: str) -> None:
        self.live.add(KeySpace().actor_liveliness(actor))
        directory._actor_event(self.sample(actor))

    def begin_rebuild(self) -> None:
        """Fence callbacks and forget presence; replay deliberately has no PUT."""

        self.generation += 1
        self.callbacks_complete = False
        for hook in tuple(self.rebuild_hooks):
            hook()

    def finish_rebuild(self) -> None:
        self.callbacks_complete = True
        for hook in tuple(self.complete_hooks):
            hook()


class Delivery(MemoryDeliveryTransport):
    def __init__(self, presence: LivelinessDirectory) -> None:
        super().__init__()
        self.presence = presence

    def is_online(self, recipient: str) -> bool:
        return self.presence.actor_online(recipient)


def wait(predicate, *, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def actor_calls(session: Session) -> list[tuple[str, float]]:
    key = KeySpace().actor_liveliness(RECIPIENT)
    return [call for call in session.calls if call[0] == key]


class WakeSink:
    def __init__(
        self,
        sender: InboxService,
        router: CorrelatedInboxEventRouter,
    ) -> None:
        self.sender = sender
        self.router = router

    def submit(self, command: WakeOutboxRecipientCommand) -> PortAdmission:
        self.sender.wake_outbox_recipient(
            command.recipient,
            now_ms=command.now_ms,
        )
        self.sender.retry_due(now_ms=command.now_ms)
        self.router.publish(
            BoolMutationCompleted(
                command.correlation_id,
                1,
                1,
                "wake_outbox_recipient",
                True,
            )
        )
        return PortAdmission.ACCEPTED


class RecipientReader:
    def outbox_recipient_page(
        self,
        *,
        after: str | None = None,
        limit: int = 64,
    ) -> tuple[str, ...]:
        return (RECIPIENT,) if after is None else ()


def test_remote_outbox_recovers_after_rebuild_misses_presence(tmp_path) -> None:
    session = Session()
    directory = LivelinessDirectory(session, actor_host_fallback=standalone_actor_host_registry)
    transport = Delivery(directory)
    sender = InboxService(tmp_path / "sender.sqlite3", transport)
    router = CorrelatedInboxEventRouter()
    wakes = RecipientWakeCoordinator(
        WakeSink(sender, router),
        router,
        RecipientReader(),
        directory.presence_projection,
        actor_host=new_actor_host(),
        completion_timeout=0.01,
        clock_ms=lambda: 2,
    )
    unbind = directory.bind_actor_online(wakes.submit)
    message = InboxMessage(
        message_id="remote-after-rebuild",
        conversation_id="dm:sender:remote",
        sender="agent:owner:node-a:sender",
        recipient=RECIPIENT,
        payload=b"cross-node message",
        intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=1,
    )
    try:
        session.put(directory, RECIPIENT)
        wait(lambda: directory.actor_online(RECIPIENT))
        session.begin_rebuild()

        transport.confirm_direct(message.message_id)
        result = sender.submit(message, now_ms=1)
        assert result.accepted and result.queued
        held = sender.outbox_item(message.message_id)
        assert held.attempts == 0

        session.finish_rebuild()
        wait(lambda: directory.actor_online(RECIPIENT))
        wait(lambda: sender.outbox_count() == 0)
        assert transport.delivered == [message.message_id]
    finally:
        unbind()
        assert wakes.close(1.0)
        sender.close()
        directory.close()


@pytest.mark.parametrize("kind", ["actor", "mailbox"])
@pytest.mark.parametrize("segment", ["~!", "~_w", "~", "~ICAg", "~YQ"])
def test_presence_ignores_invalid_device_names(kind, segment, caplog):
    session = Session()
    keys = KeySpace()
    observations = []
    directory = LivelinessDirectory(
        session,
        keys,
        observation_sink=observations.append,
        actor_host_fallback=standalone_actor_host_registry,
    )
    key_for = keys.actor_liveliness if kind == "actor" else keys.mailbox_liveliness
    online = directory.online_actors if kind == "actor" else directory.online_mailboxes
    projection_field = "actors" if kind == "actor" else "mailboxes"
    observed = dict(session.observers)[f"{keys.prefix}/liveliness/{kind}/*"]
    names = ("device-a", "device-β")
    expected = frozenset(names)

    def observe(key, change="put"):
        observed(TransportSample(key, b"", change, session.generation))

    def projected_names():
        return getattr(directory.presence_projection(), projection_field)

    def observe_directory():
        generation = directory.presence_projection().generation
        observe(key_for(names[0]))
        observe(f"{keys.prefix}/liveliness/{kind}/{segment}")
        observe(f"{keys.prefix}/liveliness/{kind}/{segment}", "delete")
        observe(key_for(names[1]))
        wait(lambda: expected <= projected_names())
        assert projected_names() == expected
        assert directory.presence_projection().generation == generation

    try:
        session.live.update(map(key_for, names))
        observe_directory()
        assert online() == names
        session.begin_rebuild()
        assert online() == ()
        observe_directory()
        session.finish_rebuild()
        assert online() == names
        assert [entry.identity for entry in observations] == list(names) * 2
        assert [
            record.getMessage() for record in caplog.records if record.name == presence_module.__name__
        ] == ["ignore invalid device names in presence"]
    finally:
        directory.close()


class MailboxSession(Session):
    """Records published messages and confirms the ones it holds."""

    def __init__(self) -> None:
        super().__init__()
        self.published: list[tuple[str, str]] = []

    def put(self, key, payload):
        self.published.append((key, json.loads(payload)["message_id"]))

    def get(self, key, *, timeout=1.0):
        held = {message_id for _key, message_id in self.published}
        return [TransportSample(key, b"ack")] if key.rsplit("/", 1)[-1] in held else []


@pytest.mark.parametrize("mailbox", ["node-m", "Team Mac β"])
@pytest.mark.parametrize("segment", ["~", "~ICAg", "~YQ", "~!"])
def test_mailbox_delivery_lists_only_valid_device_names(tmp_path, segment, mailbox):
    """Real decoding and dispatch with valid and invalid device names.

    Older daemons announce the mailbox name without encoding it.
    """

    session, keys = MailboxSession(), KeySpace()
    directory = LivelinessDirectory(
        session, keys, actor_host_fallback=standalone_actor_host_registry
    )
    observed = dict(session.observers)[keys.mailbox_liveliness_all()]
    coordinator = DeliveryCustodyCoordinator(
        tmp_path / "sender.sqlite3",
        ZenohDeliveryTransport(session, directory, receipt_timeout=0.05, origin_node="node-a"),
        _Events(),
        node_id="node-a",
        actor_host=new_actor_host(),
        service_options={"logger": Mock()},
    )
    sender = DeliveryCustodyFacade(coordinator, tmp_path / "sender.sqlite3")
    message_ids = [f"queued-{index}" for index in range(3)]
    try:
        for name in (segment, mailbox):
            key = f"{keys.prefix}/liveliness/mailbox/{name}"
            observed(TransportSample(key, b"", "put", session.generation))
        wait(lambda: mailbox in directory.online_mailboxes())
        assert directory.online_mailboxes() == (mailbox,)
        for message_id in message_ids:
            assert sender.submit(
                InboxMessage(
                    message_id=message_id,
                    conversation_id="dm:sender:remote",
                    sender="agent:owner:node-a:sender",
                    recipient=RECIPIENT,
                    payload=b"cross-node message",
                    intent="request",
                    lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                    created_at_ms=1,
                ),
                now_ms=1,
                defer_direct=True,
            ).accepted
        results = sender.retry_due(now_ms=2)
        assert [(item.accepted, item.queued, item.code) for item in results] == [(True, False, None)] * 3
        assert session.published == [
            (keys.custody(mailbox, message_id), message_id) for message_id in message_ids
        ]
        assert sender.outbox_count() == 0
    finally:
        sender.shutdown()
        coordinator.drain(5)
        directory.close()


def test_rebuild_recheck_keeps_departed_actor_offline() -> None:
    session = Session()
    directory = LivelinessDirectory(session, actor_host_fallback=standalone_actor_host_registry)
    try:
        session.put(directory, RECIPIENT)
        wait(lambda: directory.actor_online(RECIPIENT))
        session.live.clear()

        session.begin_rebuild()
        session.finish_rebuild()

        wait(lambda: actor_calls(session))
        time.sleep(0.05)
        assert not directory.actor_online(RECIPIENT)
    finally:
        directory.close()


def test_rebuild_recheck_is_bounded_and_fails_closed_on_query_failure() -> None:
    session = Session()
    directory = LivelinessDirectory(session, actor_host_fallback=standalone_actor_host_registry)
    try:
        session.put(directory, RECIPIENT)
        wait(lambda: directory.actor_online(RECIPIENT))
        session.query_error = TimeoutError("native liveliness read unanswered")

        session.begin_rebuild()
        session.finish_rebuild()

        attempts = getattr(presence_module, "_REBUILD_RECONCILE_ATTEMPTS", 3)
        wait(lambda: len(actor_calls(session)) >= attempts)
        time.sleep(0.05)
        assert len(actor_calls(session)) == attempts
        assert not directory.actor_online(RECIPIENT)
    finally:
        directory.close()


MAILBOX_KEYS = {
    "plain": ("node-m", "node-m", ["node-m"]),
    "encoded": ("Team Mac β", "~VGVhbSBNYWMgzrI", ["~VGVhbSBNYWMgzrI"]),
    "unencoded": ("Team Mac β", "Team Mac β", ["~VGVhbSBNYWMgzrI", "Team Mac β"]),
}


@pytest.mark.parametrize(("name", "segment", "queried"), MAILBOX_KEYS.values(), ids=MAILBOX_KEYS)
@pytest.mark.parametrize("change", ["rebuild", "stale-delete"])
def test_recheck_finds_a_mailbox_under_the_key_it_was_announced_with(change, name, segment, queried):
    """Older daemons announce the mailbox name without encoding it."""

    session, keys = Session(), KeySpace()
    directory = LivelinessDirectory(session, keys, actor_host_fallback=standalone_actor_host_registry)
    prefix = f"{keys.prefix}/liveliness/mailbox/"
    observed = dict(session.observers)[keys.mailbox_liveliness_all()]
    try:
        session.live.add(prefix + segment)
        observed(TransportSample(prefix + segment, b"", "put", session.generation))
        wait(lambda: directory.online_mailboxes() == (name,))
        if change == "rebuild":
            session.begin_rebuild()
            assert directory.online_mailboxes() == ()
            session.finish_rebuild()
        else:
            observed(TransportSample(prefix + segment, b"", "delete", session.generation))
        wait(lambda: len(session.calls) >= len(queried))
        wait(lambda: directory.online_mailboxes() == (name,))
        time.sleep(0.05)
        assert directory.online_mailboxes() == (name,)
        assert [key for key, _timeout in session.calls] == [prefix + item for item in queried]
        assert all(0 < timeout <= 1.0 for _key, timeout in session.calls)
    finally:
        directory.close()


@pytest.mark.parametrize("name", ["team/mac", "team *", "team $", "team?", "team #", "~team"])
def test_recheck_queries_only_the_encoded_key_when_the_name_is_not_a_segment(name):
    keys = KeySpace()
    assert keys.mailbox_liveliness_keys(name) == (keys.mailbox_liveliness(name),)
