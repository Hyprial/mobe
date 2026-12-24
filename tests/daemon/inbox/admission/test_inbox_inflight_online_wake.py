"""Online recovery wakes must survive settlement of older failed sends.

Decision record (S6 slice A3, 2026-12-22):
- ``test_online_wake_survives_inflight_failed_receipt`` runs on memory, python,
  rust, and mixed python/rust pairs (both directions) through
  ``open_transport_session``.
- ``test_retained_wakes_coalesce_and_close_drains`` uses
  ``MemoryDeliveryTransport`` only and never opens a transport session.
"""

from __future__ import annotations

from dataclasses import replace
import json
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.domain.messaging.inbox import DeliveryCustodyCoordinator, DeliveryCustodyFacade
from mobe.core.domain.messaging.inbox.actor import DispatchIoCompleted
from mobe.core.domain.messaging.inbox.contracts.ports import BoolMutationCompleted, PinnedEventClaim
from mobe.core.domain.messaging.inbox.links.io import CorrelatedInboxEventRouter
from mobe.core.domain.messaging.inbox.links.wake import RecipientWakeCoordinator
from mobe.core.domain.messaging.inbox.memory import MemoryDeliveryTransport
from mobe.core.edge.adapters.transport.transport import KeySpace, LivelinessDirectory
from mobe.core.runtime.ports.interface import ActorOnlineTransition, PresenceProjection
from mobe.kernel import PortAdmission
from tests.integration.actor_preservation.delivery.test_actor_preserved_outbox_final_attempt_wake import (
    RECIPIENT,
    _PresenceSession,
    _message,
)
from tests.support.actor_hosts import new_actor_host
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


class Events:
    def publish(self, event):
        pass


class PresenceProbe:
    def __init__(self, directory):
        self.directory = directory

    def actor_online(self, actor):
        return self.directory.actor_online(actor)

    def online_mailboxes(self):
        return ()


class SessionProbe:
    def __init__(self, session):
        self.session = session
        self.drop_frame = True
        self.native_publishes = 0
        self.native_acks = 0

    def __getattr__(self, name):
        return getattr(self.session, name)

    def put(self, key, payload):
        if not self.drop_frame:
            self.native_publishes += 1
            return self.session.put(key, payload)

    def get(self, key, **kwargs):
        samples = self.session.get(key, **kwargs)
        self.native_acks += any(s.payload == b"ack" for s in samples)
        return samples


def eventually(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


class WakeRouter(CorrelatedInboxEventRouter):
    def __init__(self):
        super().__init__()
        self.wake_settled = threading.Event()
        self.wakes = []

    def publish(self, event):
        super().publish(event)
        if (
            isinstance(event, BoolMutationCompleted)
            and event.operation == "wake_outbox_recipient"
        ):
            self.wakes.append({"result": event.result, "version": event.version})
            self.wake_settled.set()


@pytest.mark.parametrize(
    "transport_pair",
    [
        None,
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["memory", "python-python", "rust-rust", "python-rust", "rust-python"],
)
@pytest.mark.parametrize(
    "wake_first",
    [True, False],
    ids=["wake-before-failure-settlement", "wake-after-failure-settlement"],
)
def test_online_wake_survives_inflight_failed_receipt(
    tmp_path, monkeypatch, wake_first, transport_pair
):
    import mobe.core.domain.messaging.inbox.actor.internal.projection as projection_module
    import mobe.core.domain.messaging.inbox.actor.internal.receipts as receipts_module
    import mobe.core.domain.messaging.inbox.actor.worker as worker_module
    import mobe.core.domain.messaging.inbox.actor.coordinator as coordinator_module
    import mobe.core.domain.messaging.inbox.service.core as service_module

    native = transport_pair is not None
    clock = [time.time_ns() // 1_000_000]
    epoch = clock[0]
    fake_time = SimpleNamespace(
        time_ns=lambda: clock[0] * 1_000_000,
        monotonic=time.monotonic,
        sleep=time.sleep,
    )
    monkeypatch.setattr(worker_module, "time", fake_time)
    monkeypatch.setattr(coordinator_module, "time", fake_time)
    monkeypatch.setattr(receipts_module, "time", fake_time)
    monkeypatch.setattr(projection_module, "time", fake_time)
    monkeypatch.setattr(service_module, "time", fake_time)
    transport = MemoryDeliveryTransport()
    transport.set_online(RECIPIENT, True)
    receiver = endpoint = actor_token = a = b = None
    if native:
        from mobe.core.domain.messaging.inbox import ZenohDeliveryTransport, ZenohInboxEndpoint

        listen_impl, connect_impl = transport_pair
        address = free_endpoint()
        b = open_transport_session(listen_impl, listen=(address,))
        try:
            a = open_transport_session(connect_impl, connect=(address,))
        except BaseException:
            b.close(5)
            raise
        wait_pair_connected(b, a)
        directory = LivelinessDirectory(a, actor_host_fallback=standalone_actor_host_registry)
        wire = SessionProbe(a)
        wire.drop_frame = True
        transport = ZenohDeliveryTransport(
            wire, PresenceProbe(directory), origin_node="phase5-a"
        )
        rpath = tmp_path / "receiver.sqlite3"
        receiver = DeliveryCustodyFacade(
            DeliveryCustodyCoordinator(rpath, MemoryDeliveryTransport(), Events(), actor_host=new_actor_host()),
            rpath,
        )
        endpoint = ZenohInboxEndpoint(b, receiver, RECIPIENT)
        actor_token = b.declare_liveliness(KeySpace().actor_liveliness(RECIPIENT))
        eventually(lambda: directory.actor_online(RECIPIENT))
    router = WakeRouter()
    path = tmp_path / "sender.sqlite3"
    owner = DeliveryCustodyCoordinator(path, transport, router, actor_host=new_actor_host())
    inbox = DeliveryCustodyFacade(owner, path)
    if not native:
        session = _PresenceSession()
        directory = LivelinessDirectory(session, actor_host_fallback=standalone_actor_host_registry)
    wakes = RecipientWakeCoordinator(
        owner, router, inbox, directory.presence_projection, clock_ms=lambda: clock[0],
        actor_host=new_actor_host(),
    )
    stop = None
    captured, release = threading.Event(), threading.Event()
    original_sink = owner._io_worker._completion_sink
    receipts, errors = [], []
    worker = None
    message = replace(
        _message("wake-receipt-order"),
        created_at_ms=epoch,
        expires_at_ms=epoch + 300_000,
    )
    observation = {"wake_first": wake_first, "native": native}

    def held_sink(request, receipt):
        if request.kind.value == "delivery" and any(i.retry for i in request.items):
            # The hold is armed only after three real failed attempts below.
            receipts.append(receipt)
            captured.set()
            assert release.wait(3), "held real completion not released"
        return original_sink(request, receipt)

    def retry():
        try:
            inbox.retry_due(now_ms=clock[0])
        except BaseException as error:
            errors.append(repr(error))

    def scene_outbox_item():
        """Read the outbox row for the observation, or None if delivery settled it.

        #1975 follow-up: on the native transport the wake's own redelivery can
        settle before this read, and a delivered message leaves the outbox, so
        a missing row is a legitimate order there -- but only with the
        receiver's own record that it has the message, which is what the last
        assertions check too.  A row that is gone without that record was lost,
        and fails here.  On the memory transport there is no receiver that
        could prove the delivery, so a missing row fails as it always did.
        """

        item = inbox.outbox_item_for_message(message.message_id)
        if item is not None:
            return item
        assert native, (
            "the outbox row is gone on the memory transport, where no receiver "
            "could have taken the message"
        )
        assert receiver.has_received(message.message_id), (
            "the outbox row is gone and the receiver does not have the message: "
            "it was lost, not delivered by the wake's redelivery"
        )
        return None

    try:
        assert inbox.submit(message).queued
        for _ in range(2):
            clock[0] = inbox.outbox_item(message.message_id).next_attempt_ms
            assert inbox.retry_due(now_ms=clock[0])[0].queued
        item = inbox.outbox_item(message.message_id)
        assert item.attempts == 3
        assert epoch < item.next_attempt_ms < message.expires_at_ms
        owner._io_worker._completion_sink = held_sink
        clock[0] = item.next_attempt_ms
        worker = threading.Thread(target=retry, name="phase5-held-real-receipt")
        worker.start()
        assert captured.wait(3), "no real fourth completion"
        receipt = receipts[0]
        assert isinstance(receipt, DispatchIoCompleted)
        observation["receipt"] = {
            "completed_at": receipt.completed_at_ms - epoch,
            "outcomes": [
                {
                    "kind": o.kind.value,
                    "recipient_online": o.recipient_online,
                    "direct_attempted": o.direct_attempted,
                }
                for o in receipt.outcomes
            ],
        }
        clock[0] = epoch + 37_000
        if native:
            # Arrange the actual native online transition after binding, rather
            # than manufacturing a wake or relying on a history replay.
            actor_token.close()
            actor_token = None
            eventually(lambda: not directory.actor_online(RECIPIENT))
            wire.drop_frame = False
        else:
            transport.confirm_direct(message.message_id)
        stop = directory.bind_actor_online(wakes.submit)
        if not wake_first:
            release.set()
            worker.join(3)
            assert not worker.is_alive() and not errors
        if native:
            actor_token = b.declare_liveliness(KeySpace().actor_liveliness(RECIPIENT))
        else:
            session.actor_event(RECIPIENT)
        assert router.wake_settled.wait(3)
        after_wake = scene_outbox_item()
        observation["after_wake_due"] = (
            None if after_wake is None else after_wake.next_attempt_ms - epoch
        )
        observation["after_wake_settled"] = after_wake is None
        observation["wake_receipts"] = router.wakes
        if wake_first:
            release.set()
            worker.join(3)
            assert not worker.is_alive() and not errors
        owner._io_worker._completion_sink = original_sink
        item = scene_outbox_item()
        observation["final_due"] = None if item is None else item.next_attempt_ms - epoch
        observation["attempts"] = None if item is None else item.attempts
        observation["settled_before_scene_read"] = item is None
        observation["online"] = directory.actor_online(RECIPIENT)
        clock[0] = epoch + 90_000
        result = inbox.retry_due(now_ms=clock[0])
        observation["retry_at_90"] = [
            {"queued": x.queued, "accepted": x.accepted} for x in result
        ]
        observation["outbox_at_90"] = inbox.outbox_count()
        if native:
            observation["receiver_has_received"] = receiver.has_received(
                message.message_id
            )
            observation["receiver_pending"] = [
                m.message_id for m in receiver.pending_messages(RECIPIENT)
            ]
            observation["native_publishes"] = wire.native_publishes
            observation["native_ack_seen"] = wire.native_acks > 0
            assert receiver.has_received(message.message_id), (
                "online wake lost: receiver still empty after recovery"
            )
        assert inbox.outbox_count() == 0, (
            "committed online wake was lost behind failed receipt settlement"
        )
    finally:
        release.set()
        if worker is not None:
            worker.join(3)
        owner._io_worker._completion_sink = original_sink
        if stop is not None:
            stop()
        observation["wake_close"] = wakes.close(1)
        directory.close()
        inbox.close()
        if actor_token is not None:
            actor_token.close()
        if endpoint is not None:
            endpoint.close()
        if receiver is not None:
            receiver.close()
        if a is not None:
            try:
                a.close(5)
            finally:
                b.close(5)
        observation["errors"] = errors
        (tmp_path / "observation.json").write_text(json.dumps(observation, indent=2))


@pytest.mark.parametrize(
    "outcome", ["queued", "error", "delivered", "expired", "pruned"]
)
def test_retained_wakes_coalesce_and_close_drains(tmp_path, monkeypatch, outcome):
    import mobe.core.domain.messaging.inbox.actor.internal.projection as projection_module
    import mobe.core.domain.messaging.inbox.actor.internal.receipts as receipts_module
    import mobe.core.domain.messaging.inbox.actor.worker as worker_module
    import mobe.core.domain.messaging.inbox.actor.coordinator as coordinator_module
    import mobe.core.domain.messaging.inbox.service.core as service_module

    clock = [time.time_ns() // 1_000_000]
    start = clock[0]
    fake_time = SimpleNamespace(
        time_ns=lambda: clock[0] * 1_000_000,
        monotonic=time.monotonic,
        sleep=time.sleep,
    )
    monkeypatch.setattr(worker_module, "time", fake_time)
    monkeypatch.setattr(coordinator_module, "time", fake_time)
    monkeypatch.setattr(receipts_module, "time", fake_time)
    monkeypatch.setattr(projection_module, "time", fake_time)
    monkeypatch.setattr(service_module, "time", fake_time)
    entered, release = threading.Event(), threading.Event()
    transport = MemoryDeliveryTransport()
    transport.set_online(RECIPIENT, True)

    hold_budget_seconds = 60

    def held_deliver(message):
        entered.set()
        assert release.wait(hold_budget_seconds)
        if outcome == "error":
            raise OSError("controlled delivery failure")
        return outcome == "delivered"

    monkeypatch.setattr(transport, "deliver", held_deliver)
    path = tmp_path / "close.sqlite3"
    owner = DeliveryCustodyCoordinator(path, transport, Events(), actor_host=new_actor_host())
    inbox = DeliveryCustodyFacade(owner, path)
    submit_inbox = DeliveryCustodyFacade(owner, path, timeout=hold_budget_seconds)
    message = replace(
        _message("held-close"), created_at_ms=start, expires_at_ms=start + 1000
    )
    results, errors = [], []

    def submit():
        try:
            results.append(submit_inbox.submit(message))
        except BaseException as error:
            errors.append(repr(error))

    thread = threading.Thread(target=submit)
    thread.start()
    try:
        assert entered.wait(3)
        for index in range(64):
            assert inbox.wake_outbox_recipient(RECIPIENT, now_ms=start + index)
        assert not inbox.wake_outbox_recipient(
            "agent:owner:node-c:unrelated", now_ms=start
        )
        [pending] = owner._active_handler._pending_io.values()
        assert pending.online_wakes == ((message.message_id, start + 63),)
        assert len(pending.online_wakes) <= len(pending.request.items)
        if outcome == "pruned":
            assert inbox.prune_outbox(undeliverable=lambda _: True, now_ms=start)
            assert inbox.outbox_count() == 0
        assert not owner.drain(0.01).complete
        assert owner._active_handler._pending_io
        if outcome == "expired":
            clock[0] = start + 2000
        release.set()
        thread.join(3)
        assert not thread.is_alive() and not errors
        assert len(results) == 1
        eventually(lambda: owner._active_handler._pending_io == {})
        if outcome in {"delivered", "pruned"}:
            assert inbox.outbox_count() == 0
        else:
            row = inbox.outbox_item(message.message_id)
            assert row.attempts == 1
            assert row.expires_at_ms == start + 1000
            if outcome == "expired":
                assert row.next_attempt_ms == start + 1000
            else:
                assert row.next_attempt_ms == start + 63
    finally:
        release.set()
        thread.join(3)
        assert owner.drain(2).complete


_WATCHDOG_SECONDS = 30.0


class SettlingInbox:
    """Accept every wake command and complete it at once."""

    def __init__(self):
        self.commands = []

    def submit(self, command):
        self.commands.append(command)
        return PortAdmission.ACCEPTED

    def claim_pinned(self, _correlation_id):
        return PinnedEventClaim.OWNER

    def wait(self, correlation_id, _timeout):
        return BoolMutationCompleted(correlation_id, 1, 1, "wake_outbox_recipient", True)

    def release_pinned(self, _correlation_id):
        pass

    def outbox_recipient_page(self, *, after=None, limit=64):
        return ()


class HeldCompletionHost:
    """Hold each lane completion, so a finished job still occupies its slot."""

    def __init__(self, host):
        self.host = host
        self.finished, self.release = threading.Event(), threading.Event()

    def effect_lane(self, *, complete, **options):
        def held(completion):
            self.finished.set()
            assert self.release.wait(_WATCHDOG_SECONDS)
            return complete(completion)

        return self.host.effect_lane(complete=held, **options)


def wake_coordinator(actor_host, inbox, presence=None):
    projection = PresenceProjection(1, actors=frozenset({RECIPIENT}))
    return RecipientWakeCoordinator(
        inbox, inbox, inbox, presence or (lambda: projection), actor_host=actor_host
    )


def wake_threads():
    return [t for t in threading.enumerate() if t.name.startswith("mobe-recipient-wake")]


def test_idle_wake_worker_waits_without_a_timeout(monkeypatch, actor_host):
    waits, parked = [], threading.Event()
    original = threading.Condition.wait

    def wait(self, timeout=None):
        if threading.current_thread().name.startswith("mobe-recipient-wake"):
            waits.append(timeout)
            parked.set()
        return original(self, timeout)

    monkeypatch.setattr(threading.Condition, "wait", wait)
    wakes = wake_coordinator(actor_host, SettlingInbox())
    try:
        assert parked.wait(_WATCHDOG_SECONDS)
        assert set(waits) == {None}
    finally:
        assert wakes.close(_WATCHDOG_SECONDS)


def test_transition_after_the_last_check_of_a_finished_job_is_handled(actor_host):
    host, inbox = HeldCompletionHost(actor_host), SettlingInbox()
    wakes = wake_coordinator(host, inbox)
    try:
        wakes.submit(ActorOnlineTransition(1, RECIPIENT, 1))
        assert host.finished.wait(_WATCHDOG_SECONDS)
        assert len(inbox.commands) == 1 and wakes.pending_count == 0
        assert wakes.submit(ActorOnlineTransition(1, RECIPIENT, 2)) is PortAdmission.ACCEPTED
        host.release.set()
        eventually(lambda: wakes.pending_count == 0)
        assert len(inbox.commands) == 2
    finally:
        host.release.set()
        assert wakes.close(_WATCHDOG_SECONDS)


def test_a_presence_read_that_stops_its_thread_does_not_lose_the_wake(actor_host):
    projection = PresenceProjection(1, actors=frozenset({RECIPIENT}))
    failures = [SystemExit("presence probe stopped")]

    def presence():
        if threading.current_thread().name.startswith("mobe-recipient-wake") and failures:
            raise failures.pop()
        return projection

    inbox = SettlingInbox()
    wakes = wake_coordinator(actor_host, inbox, presence)
    wakes.submit(ActorOnlineTransition(1, RECIPIENT, 1))
    assert wakes.close(_WATCHDOG_SECONDS)
    assert len(inbox.commands) == 1


def test_wake_close_is_bounded_while_work_is_in_flight_and_can_be_repeated(actor_host):
    entered, release = threading.Event(), threading.Event()

    class HeldInbox(SettlingInbox):
        def submit(self, command):
            entered.set()
            assert release.wait(_WATCHDOG_SECONDS)
            return super().submit(command)

    before = len(wake_threads())
    wakes = wake_coordinator(actor_host, HeldInbox())
    wakes.submit(ActorOnlineTransition(1, RECIPIENT, 1))
    try:
        assert entered.wait(_WATCHDOG_SECONDS)
        assert not wakes.close(0.05)
        assert wakes.submit(ActorOnlineTransition(1, RECIPIENT, 2)) is PortAdmission.CLOSING
    finally:
        release.set()
        assert wakes.close(_WATCHDOG_SECONDS)
    assert wakes.close(0.0)
    assert len(wake_threads()) == before


def test_a_wake_that_outlives_close_ends_its_worker_without_a_second_close(actor_host):
    entered, release = threading.Event(), threading.Event()

    class HeldInbox(SettlingInbox):
        def submit(self, command):
            entered.set()
            assert release.wait(_WATCHDOG_SECONDS)
            return super().submit(command)

    before, inbox = len(wake_threads()), HeldInbox()
    wakes = wake_coordinator(actor_host, inbox)
    wakes.submit(ActorOnlineTransition(1, RECIPIENT, 1))
    try:
        assert entered.wait(_WATCHDOG_SECONDS)
        assert not wakes.close(0.05)
    finally:
        release.set()
    eventually(lambda: len(wake_threads()) == before)
    assert len(inbox.commands) == 1 and wakes.pending_count == 0


def test_unused_wake_coordinator_closes(actor_host):
    before = len(wake_threads())
    assert wake_coordinator(actor_host, SettlingInbox()).close(_WATCHDOG_SECONDS)
    assert len(wake_threads()) == before
