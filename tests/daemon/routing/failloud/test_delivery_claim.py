"""UUID addressing §2.3: an unclaimed self-node recipient fails terminally.

The 2026-10-23 incident shape: a self-node ``agent:`` recipient nothing on
this node claims was committed with ``ACK_RECEIVED`` and parked in the inbox
forever.  With the claim predicate injected through wiring, every path into
the local receive -- direct local delivery, the custody/mailbox pump and
network ingress -- ends such a message in a terminal failure instead.  With
no predicate (the switch off) the inbox behaves exactly as before.
"""

from __future__ import annotations

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from mobe.kernel import check_summary
import pytest

from mobe.identity import DestroyPlan
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    DeliveryLifecycle,
    HoldReason,
    InboxMessage,
    InboxService,
    LocalFirstDeliveryTransport,
    MemoryDeliveryTransport,
    TerminalState,
)
from mobe.kernel import DaemonRequestError, canonical_agent_uri, member_actor_uri
from tests.daemon.routing.failloud.conftest import NODE, OWNER, name_uri
from tests.support.actor_hosts import new_actor_host

SENDER = name_uri("a.bbbbbbbbbbbbbbbbbbbbbbbbbb")
GHOST = name_uri("ghost")
CLAIMED = name_uri("a.cccccccccccccccccccccccccc")


def _claimed(recipient: str) -> bool:
    return recipient != GHOST


def _message(recipient: str, message_id: str, sender: str = SENDER) -> InboxMessage:
    return InboxMessage(
        message_id=message_id,
        conversation_id="c-claim",
        sender=sender,
        recipient=recipient,
        payload=b'{"message":"hi"}',
        intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=1,
    )


def _wired(tmp_path: Path, *, claim=_claimed):
    network = MemoryDeliveryTransport()
    delivery = LocalFirstDeliveryTransport(
        network,
        origin_node=NODE,
        local_node_id=NODE,
        local_owner=OWNER,
        recipient_claimed=claim,
    )
    inbox = InboxService(
        tmp_path / "inbox.sqlite3",
        delivery,
        node_id=NODE,
        recipient_claimed=claim,
    )
    delivery.bind_receiver(inbox.receive)
    return inbox, delivery, network


def _record(inbox, message_id: str, sender: str = SENDER):
    (record,) = inbox.delivery_status_records(sender, message_id=message_id)
    return record


def test_local_direct_delivery_to_an_unclaimed_recipient_is_terminal(
    tmp_path: Path,
) -> None:
    inbox, _delivery, network = _wired(tmp_path)
    try:
        result = inbox.submit(_message(GHOST, "m-direct"), now_ms=1)

        assert (result.accepted, result.queued, result.code) == (
            False,
            False,
            "TARGET_UNRESOLVED",
        )
        assert inbox.pending_messages(GHOST) == ()
        assert inbox.outbox_count() == 0
        assert inbox.dlq_count() == 1
        record = _record(inbox, "m-direct")
        assert record.state is TerminalState.EXPIRED
        assert record.reason == "TARGET_UNRESOLVED"
        assert network.delivered == []
    finally:
        inbox.close()


def test_custody_pump_to_an_unclaimed_recipient_is_terminal(tmp_path: Path) -> None:
    inbox, _delivery, _network = _wired(tmp_path)
    try:
        assert inbox.accept_custody(
            _message(GHOST, "m-custody"), mailbox_node=NODE, now_ms=1
        ).acknowledged
        (outcome,) = inbox.retry_custody_due(now_ms=2)

        assert (outcome.accepted, outcome.queued, outcome.code) == (
            False,
            False,
            "TARGET_UNRESOLVED",
        )
        assert inbox.custody_count() == 0
        assert inbox.pending_messages(GHOST) == ()
        assert inbox.dlq_count() == 1
        record = _record(inbox, "m-custody")
        assert record.state is TerminalState.EXPIRED
        assert record.reason == "TARGET_UNRESOLVED"
    finally:
        inbox.close()


def test_outbox_pump_to_an_unclaimed_recipient_reports_the_terminal_code(
    tmp_path: Path,
) -> None:
    inbox, _delivery, _network = _wired(tmp_path)
    try:
        queued = inbox.submit(_message(GHOST, "m-pump"), now_ms=1, defer_direct=True)
        assert queued.queued is True

        (outcome,) = inbox.retry_due(now_ms=2)

        assert (outcome.accepted, outcome.queued, outcome.code) == (
            False,
            False,
            "TARGET_UNRESOLVED",
        )
        assert inbox.outbox_count() == 0
        assert inbox.dlq_count() == 1
    finally:
        inbox.close()


def test_network_ingress_to_an_unclaimed_recipient_is_refused(tmp_path: Path) -> None:
    remote_sender = "agent:op:far-node:a.dddddddddddddddddddddddddd"
    inbox, _delivery, _network = _wired(tmp_path)
    try:
        result = inbox.receive(_message(GHOST, "m-remote", sender=remote_sender))

        assert result.accepted is False
        assert result.acknowledged is False
        assert result.code == "TARGET_UNRESOLVED"
        assert inbox.pending_messages(GHOST) == ()
        record = _record(inbox, "m-remote", sender=remote_sender)
        assert record.state is TerminalState.REFUSED
        assert record.reason == "TARGET_UNRESOLVED"
        (notice,) = inbox.take_pending_link_notices()
        assert notice.target_node == "far-node"
        assert notice.notice.recipient == remote_sender
        inbox.receive(_message(GHOST, "消息" * 200, sender=remote_sender))
        (longer,) = inbox.take_pending_link_notices()
        for item in (notice, longer):
            assert check_summary(item.notice.summary, required=True).startswith("message ")
    finally:
        inbox.close()


def test_a_redelivered_accepted_message_still_acks_as_a_duplicate(
    tmp_path: Path,
) -> None:
    claims = {"ghost": True}
    inbox, _delivery, _network = _wired(
        tmp_path, claim=lambda recipient: recipient != GHOST or claims["ghost"]
    )
    try:
        assert inbox.receive(_message(GHOST, "m-dup")).accepted
        claims["ghost"] = False

        again = inbox.receive(_message(GHOST, "m-dup"))

        assert again.duplicate is True
        assert again.acknowledged is True
    finally:
        inbox.close()


def test_the_claim_is_asked_outside_the_receive_write_transaction(
    tmp_path: Path,
) -> None:
    """The predicate reads the agent registry, desired state and presence;
    it must not run while receive holds the inbox SQLite write lock."""

    held: list[bool] = []
    services: list[InboxService] = []

    def claim(recipient: str) -> bool:
        held.append(services[0]._db.in_transaction)
        return recipient != GHOST

    inbox, _delivery, _network = _wired(tmp_path, claim=claim)
    services.append(inbox)
    remote_sender = "agent:op:far-node:a.dddddddddddddddddddddddddd"
    try:
        assert inbox.receive(_message(CLAIMED, "m-in", sender=remote_sender)).accepted
        refused = inbox.receive(_message(GHOST, "m-out", sender=remote_sender))
        again = inbox.receive(_message(CLAIMED, "m-in", sender=remote_sender))

        assert refused.code == "TARGET_UNRESOLVED"
        assert (again.duplicate, again.acknowledged) == (True, True)
        assert held and not any(held)
    finally:
        inbox.close()


def test_claimed_recipient_and_no_predicate_keep_ack_received(tmp_path: Path) -> None:
    inbox, _delivery, _network = _wired(tmp_path)
    plain, _plain_delivery, _ = _wired(tmp_path / "plain", claim=None)
    try:
        inbox.submit(_message(CLAIMED, "m-claimed"), now_ms=1)
        plain.submit(_message(GHOST, "m-legacy"), now_ms=1)

        for service, recipient, message_id in (
            (inbox, CLAIMED, "m-claimed"),
            (plain, GHOST, "m-legacy"),
        ):
            assert [m.message_id for m in service.pending_messages(recipient)] == [
                message_id
            ]
            record = _record(service, message_id)
            assert record.state is TerminalState.FETCHED
            assert record.reason == HoldReason.ACK_RECEIVED.value
    finally:
        inbox.close()
        plain.close()


def test_unclaimed_recipient_is_never_handed_to_a_custody_mailbox(
    tmp_path: Path,
) -> None:
    network = MemoryDeliveryTransport()
    network.online_mailboxes = lambda: ("mailbox-node",)  # type: ignore[method-assign]
    delivery = LocalFirstDeliveryTransport(
        network,
        local_node_id=NODE,
        local_owner=OWNER,
        recipient_claimed=_claimed,
    )

    assert delivery.transfer_custody("mailbox-node", _message(GHOST, "m-x")) is False
    assert delivery.transfer_custody("mailbox-node", _message(CLAIMED, "m-y")) is (
        network.transfer_custody("mailbox-node", _message(CLAIMED, "m-y"))
    )


def test_actor_authority_submit_to_an_unclaimed_recipient_is_terminal(
    tmp_path: Path,
) -> None:
    network = MemoryDeliveryTransport()
    delivery = LocalFirstDeliveryTransport(
        network,
        origin_node=NODE,
        local_node_id=NODE,
        local_owner=OWNER,
        recipient_claimed=_claimed,
    )
    database = tmp_path / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database,
        delivery,
        SimpleNamespace(publish=lambda _event: None),
        node_id=NODE,
        service_options={"recipient_claimed": _claimed}, actor_host=new_actor_host(),
    )
    facade = DeliveryCustodyFacade(coordinator, database)
    delivery.bind_receiver(facade.receive)
    try:
        facade.submit(_message(GHOST, "m-actor"))
        deadline = time.monotonic() + 10
        while facade.dlq_count() == 0 and time.monotonic() < deadline:
            time.sleep(0.02)

        assert facade.dlq_count() == 1
        assert facade.outbox_count() == 0
        assert facade.pending_messages(GHOST) == ()
        record = _record(facade, "m-actor")
        assert record.state is TerminalState.EXPIRED
        assert record.reason == "TARGET_UNRESOLVED"
    finally:
        facade.close()


def test_daemon_claim_drives_the_actor_authority_end_to_end(
    flipped, tmp_path: Path
) -> None:
    """The real ``_local_recipient_claimed``, wired as production wires it
    and called from the inbox actor thread: an unclaimed name is terminal
    on local delivery and refused on network ingress, a live id is kept."""

    worker = flipped.agents.require("worker")
    ghost = name_uri("ghost")
    claim = flipped._local_recipient_claimed
    delivery = LocalFirstDeliveryTransport(
        MemoryDeliveryTransport(),
        origin_node=NODE,
        local_node_id=NODE,
        local_owner=OWNER,
        recipient_claimed=claim,
    )
    database = tmp_path / "authority" / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database,
        delivery,
        SimpleNamespace(publish=lambda _event: None),
        node_id=NODE,
        service_options={"recipient_claimed": claim}, actor_host=new_actor_host(),
    )
    facade = DeliveryCustodyFacade(coordinator, database)
    delivery.bind_receiver(facade.receive)
    try:
        facade.submit(_message(ghost, "m-ghost"))
        facade.submit(_message(worker.uri, "m-worker"))
        deadline = time.monotonic() + 10
        while (
            facade.dlq_count() == 0 or not facade.pending_messages(worker.uri)
        ) and time.monotonic() < deadline:
            time.sleep(0.02)

        assert facade.dlq_count() == 1
        assert facade.pending_messages(ghost) == ()
        assert [m.message_id for m in facade.pending_messages(worker.uri)] == [
            "m-worker"
        ]
        assert _record(facade, "m-ghost").reason == "TARGET_UNRESOLVED"
        assert _record(facade, "m-worker").reason == HoldReason.ACK_RECEIVED.value

        remote = "agent:op:far-node:a.dddddddddddddddddddddddddd"
        refused = facade.receive(_message(ghost, "m-remote", sender=remote))
        assert (refused.accepted, refused.code) == (False, "TARGET_UNRESOLVED")
    finally:
        facade.close()


def _save_plan(app, worker) -> None:
    reservation = app._reserve_agent_destroy(worker.actor)
    try:
        app.agents.save_destroy_plan(
            DestroyPlan(worker.agent_id, worker.entity_token, worker.actor, (), "3", None),
            (), reservation_token=reservation.reservation_token,
        )
    finally:
        app._release_agent_destroy_reservation(reservation.reservation_token)


@pytest.fixture
def owned_inbox(flipped, tmp_path, monkeypatch):
    claim = flipped._local_recipient_claimed
    delivery = LocalFirstDeliveryTransport(
        MemoryDeliveryTransport(), origin_node=NODE, local_node_id=NODE,
        local_owner=OWNER, recipient_claimed=claim,
    )
    database = tmp_path / "owned" / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database, delivery, SimpleNamespace(publish=lambda _event: None),
        node_id=NODE, service_options={"recipient_claimed": claim}, actor_host=new_actor_host(),
    )
    inbox = DeliveryCustodyFacade(coordinator, database)
    delivery.bind_receiver(inbox.receive)
    with monkeypatch.context() as patch:
        patch.setattr(flipped, "_inbox", inbox)
        try:
            yield inbox
        finally:
            inbox.close()


def test_replay_before_deleting_refusal(flipped, owned_inbox) -> None:
    worker = flipped.agents.rename("worker", "Worker-Prime")
    sender = flipped.agents.require("driver").uri

    def send(target: str, key: str) -> dict:
        return flipped.handle("message.send", {
            "from": sender, "to": [target], "summary": "hi", "message": "hi",
            "idempotencyKey": key,
        })

    def reply(message_id: str) -> dict:
        return flipped.handle("message.reply", {
            "from": sender, "messageId": message_id, "summary": "hi", "message": "hi",
        })

    first = send(worker.display_name, "old-send")["deliveries"]
    assert first[0]["accepted"]
    assert owned_inbox.ack(worker.uri, first[0]["messageId"]).acknowledged
    assert owned_inbox.receive(_message(sender, "old-request", sender=worker.uri)).accepted
    assert owned_inbox.receive(_message(sender, "pending-request", sender=worker.uri)).accepted
    first_reply = reply("old-request")
    assert first_reply["replied"] and first_reply["acknowledged"]
    _save_plan(flipped, worker)
    assert send(worker.display_name, "old-send")["deliveries"] == first
    assert reply("old-request") == first_reply
    denied = reply("pending-request")
    assert (denied["code"], denied["acknowledged"]) == ("TARGET_UNRESOLVED", False)
    assert owned_inbox.harness_failure_original(first[0]["messageId"]) is not None

    for spelling in (
        worker.actor, worker.display_name, worker.uri, name_uri(worker.actor),
        name_uri(worker.display_name), member_actor_uri(worker.actor, "shell"),
        name_uri(member_actor_uri(worker.actor, "shell")),
        name_uri(member_actor_uri(worker.agent_id, "shell")),
    ):
        with pytest.raises(DaemonRequestError) as refused:
            send(spelling, "new-send")
        assert refused.value.code == "TARGET_UNRESOLVED", spelling

    remote = canonical_agent_uri(OWNER, "far-node", worker.actor)
    assert send(remote, "remote-send")["deliveries"][0]["accepted"]
    message = _message(worker.uri, "new-inbound")
    assert flipped._inbox.receive(message).code == "TARGET_UNRESOLVED"
    assert flipped._inbox.accept_custody(message, mailbox_node=NODE).code == "TARGET_UNRESOLVED"
    result = flipped._inbox.submit(message, defer_direct=True)
    assert (result.accepted, result.queued, result.code) == (False, False, "TARGET_UNRESOLVED")


@pytest.mark.parametrize("path", ["outbox", "custody", "submit"])
@pytest.mark.parametrize("succeeds", [True, False], ids=["success", "failure"])
@pytest.mark.parametrize("remote", [False, True], ids=["local", "remote-same-name"])
def test_retry_only_member_is_undelivered_on_late_result(flipped, tmp_path, path, succeeds, remote):
    class HeldTransport(MemoryDeliveryTransport):
        def is_online(self, recipient):
            return True

        def deliver(self, message):
            entered.set()
            assert release.wait(5)
            if not succeeds:
                raise RuntimeError("late failure")
            return True

    worker = flipped.agents.rename("worker", "Worker-Prime")
    recipient = canonical_agent_uri(
        OWNER, "far-node" if remote else NODE, member_actor_uri(worker.actor, "shell"),
    )
    entered, release = Event(), Event()
    database = tmp_path / "late" / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database, HeldTransport(), SimpleNamespace(publish=lambda _event: None),
        node_id=NODE, service_options={"recipient_claimed": flipped._local_recipient_claimed},
        actor_host=new_actor_host(),
    )
    inbox = DeliveryCustodyFacade(coordinator, database)
    sender = flipped.agents.require("driver").uri
    message = replace(_message(recipient, "m-late", sender), intent="reply", idempotency_key="reply:original")
    try:
        assert inbox.receive(_message(sender, "original", sender=recipient)).accepted
        if path == "outbox":
            assert inbox.submit(message, defer_direct=True).queued
        if path == "custody":
            assert inbox.accept_custody(message, mailbox_node=NODE).acknowledged
        with ThreadPoolExecutor(max_workers=1) as executor:
            if path == "submit":
                future = executor.submit(inbox.submit, message)
            else:
                retry = inbox.retry_due if path == "outbox" else inbox.retry_custody_due
                future = executor.submit(retry)
            try:
                assert entered.wait(5)
                _save_plan(flipped, worker)
                inbox.discard_retries(
                    owner=OWNER, machine=NODE, name=worker.actor,
                    display=worker.display_name, agent_id=worker.agent_id,
                )
                assert inbox.dlq_count() == int(not remote)
            finally:
                release.set()
            result = future.result(timeout=5)
        outcome = result if path == "submit" else result[0]
        if remote:
            assert (outcome.accepted, outcome.queued) == (True, not succeeds)
            assert inbox.dlq_count() == 0
        else:
            assert (outcome.accepted, outcome.queued, outcome.code) == (False, False, "TARGET_UNRESOLVED")
            assert inbox.outbox_count() == inbox.custody_count() == 0
            record = _record(inbox, message.message_id, sender=sender)
            assert (record.state, record.reason) == (TerminalState.EXPIRED, "TARGET_UNRESOLVED")
            (plan, _agent) = flipped.agents.find_destroy_plan(worker.agent_id)
            flipped.agents.remove_destroy_plan(plan)
            late = inbox.receive(message)
            assert (late.acknowledged, late.wake, late.code) == (False, False, "TARGET_UNRESOLVED")
            assert [row.message_id for row in inbox.pending_messages(sender)] == ["original"]
            if path != "custody":
                assert inbox.reply_submission_result(message.message_id) == outcome
    finally:
        inbox.close()


def test_received_message_keeps_ack_after_discard(flipped, owned_inbox):
    worker = flipped.agents.require("worker")
    message = _message(worker.uri, "received-before-discard")
    assert owned_inbox.accept_custody(message, mailbox_node=NODE).acknowledged
    assert owned_inbox.receive(message).accepted
    assert owned_inbox.ack(worker.uri, message.message_id).acknowledged
    _save_plan(flipped, worker)
    owned_inbox.discard_retries(owner=OWNER, machine=NODE, name=worker.actor, display=worker.display_name, agent_id=worker.agent_id)
    assert (owned_inbox.custody_count(), owned_inbox.dlq_count()) == (0, 1)
    assert _record(owned_inbox, message.message_id).state == TerminalState.FETCHED
    replay = owned_inbox.receive(message)
    assert (replay.accepted, replay.acknowledged, replay.duplicate, replay.code) == (False, True, True, None)


def test_discarded_marker_does_not_block_other_endpoint(flipped, owned_inbox):
    worker = flipped.agents.require("worker")
    local = _message(worker.uri, "shared-id")
    remote = replace(local, recipient=canonical_agent_uri(OWNER, "far-node", worker.actor))
    assert owned_inbox.accept_custody(local, mailbox_node=NODE).acknowledged
    assert owned_inbox.submit(remote, defer_direct=True).queued
    _save_plan(flipped, worker)
    owned_inbox.discard_retries(owner=OWNER, machine=NODE, name=worker.actor, display=worker.display_name, agent_id=worker.agent_id)
    assert (owned_inbox.outbox_count(), owned_inbox.custody_count()) == (1, 0)
    plan, _ = flipped.agents.find_destroy_plan(worker.agent_id)
    flipped.agents.remove_destroy_plan(plan)
    assert owned_inbox.receive(local).code == "TARGET_UNRESOLVED"
    other_sender = replace(local, sender=name_uri("different-sender"))
    assert owned_inbox.receive(other_sender).accepted
    assert owned_inbox.accept_custody(remote, mailbox_node=NODE).acknowledged


def test_discard_retries_rolls_back_both_tables_on_write_failure(flipped, tmp_path):
    worker = flipped.agents.rename("worker", "Worker-Prime")
    inbox, _, _ = _wired(tmp_path / "rollback", claim=flipped._local_recipient_claimed)
    target = dict(owner=OWNER, machine=NODE, name=worker.actor, display=worker.display_name, agent_id=worker.agent_id)
    try:
        assert inbox.submit(_message(worker.display_name, "outbox"), defer_direct=True).queued
        assert inbox.accept_custody(_message(worker.uri, "custody"), mailbox_node=NODE).acknowledged
        _save_plan(flipped, worker)
        inbox._db.execute(
            "CREATE TRIGGER fail_custody_delete BEFORE DELETE ON custody BEGIN "
            "SELECT RAISE(ABORT, 'injected custody delete failure'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match="injected custody delete failure"):
            inbox.discard_retries(**target)
        assert (inbox.outbox_count(), inbox.custody_count(), inbox.dlq_count()) == (1, 1, 0)
        assert inbox.delivery_status_records(SENDER) == ()
        inbox._db.execute("DROP TRIGGER fail_custody_delete")
        inbox.discard_retries(**target)
        inbox.discard_retries(**target)
        assert (inbox.outbox_count(), inbox.custody_count(), inbox.dlq_count()) == (0, 0, 2)
    finally:
        inbox.close()
