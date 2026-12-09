"""UC01 freezes the three installed states reused by the UC09 cutover exercise."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from tests.daemon.conversations.user_target.user_target_support import boot_with_user_agent
from mobe.core.app.application.messaging.inbox_surface.send_targets import user
from mobe.core.domain.messaging.user_delivery.actor import UserDeliveryActor
from mobe.core.domain.messaging.user_delivery.receiver import ReceiverUserDelivery
from mobe.core.edge.adapters.storage.user_delivery.ledger import UserDeliveryLedger
from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkSdkError
from mobe.core.engine import AdmissionResult
from mobe.core.runtime.ports.interface import UserDeliveryRequest
from mobe.core.edge.adapters.transport.user_delivery.interface import ZenohUserDeliveryEndpoint, ZenohUserDeliveryTransport
from mobe.kernel import ipc_errors
from tests.daemon.conversations.bypass.bypass_support import stored
from tests.support.identity.cell_push import bind_user_agent, fail_chats
from tests.support.golden.app import ADAPTER, FROZEN_MS, golden_daemon as golden_daemon
from tests.support.user_cell.serving import selected_peer as selected_peer

from .historical_delivery import archive, check_archived_bodies, install_databases, install_segments
from .installed_cases import SAMPLES, delivered_installation, guest_installation, unknown_installation


def test_delivered_installation(tmp_path, monkeypatch) -> None:
    delivered_installation(tmp_path, monkeypatch)


@pytest.mark.parametrize("column", ["ref", "payload_sha256", "cell_id"])
def test_history_index_must_identify_the_archived_record(tmp_path, column):
    install_databases(tmp_path)
    install_segments(tmp_path)
    message_id = archive()["delivery"]["messageId"]
    assert check_archived_bodies(tmp_path, message_id) == ["inbox", "sender_copies"]
    with closing(sqlite3.connect(tmp_path / "state" / "conversation-records.sqlite3")) as db, db:
        changed = db.execute(f"UPDATE records SET {column}=? WHERE source=? AND position=?", ("different", "sender_copies", 2))
        assert changed.rowcount == 1
    with pytest.raises(AssertionError):
        check_archived_bodies(tmp_path, message_id)


def test_unknown_push_reopens_original_receipt(golden_daemon, monkeypatch) -> None:
    unknown_installation(boot_with_user_agent(golden_daemon, monkeypatch))


def test_guest_has_no_trusted_home_binding(tmp_path) -> None:
    guest_installation(tmp_path / "guest-home")


def _request_from_installation(original):
    return UserDeliveryRequest(
        message_id=original["messageId"], owner=original["target"].removeprefix("user:"), sender=original["from"],
        idempotency_key=original["idempotencyKey"], conversation_id=original["conversationId"],
        message="sample", attempt_id="recovery",
    )


def _installed_receiver(app, ledger):
    return ReceiverUserDelivery(
        node_id="installed-receiver", ledger=ledger, owns=lambda owner: user.accepts_owner_copy(app, owner),
        owner_push=lambda value: user.push_owner_copy(app, value),
        owner_receipt=lambda value: user.original_owner_copy(app, value),
    )


@pytest.mark.parametrize(("installed_receipt", "expect_original", "expect_push"), [
    (False, False, False),
    (True, False, False),
], ids=["empty-ledger", "archived-receipt"])
def test_display_name_broadcast_on_an_installed_home(
    golden_daemon, monkeypatch, actor_host, installed_receipt, expect_original, expect_push,
):
    booted = boot_with_user_agent(golden_daemon, monkeypatch)
    app = booted.app
    bind_user_agent(app, ADAPTER)
    fail_chats(booted.daemon.gateway, monkeypatch, {"oc_dm_chat": LarkSdkError("no message id")})
    sample = json.loads((SAMPLES / "unknown.json").read_text())
    request = _request_from_installation(sample["request"])
    path = app.state_dir / "user-deliveries.json"
    frozen = (SAMPLES / "unknown-install" / path.name).read_bytes()
    if installed_receipt:
        path.write_bytes(frozen)

    replies = []
    for attempt in ("initial", "retry"):
        ledger = UserDeliveryLedger(path, clock_ms=lambda: FROZEN_MS)
        actor = UserDeliveryActor(_installed_receiver(app, ledger), actor_host=actor_host)
        try:
            assert actor.admit(replace(request, attempt_id=attempt)) is AdmissionResult.ACCEPTED
        finally:
            assert actor.close(5)
        replies.append(actor.receipt(attempt, sender=request.sender))
        assert ledger.get(request.idempotency_key) == ledger.by_message_id(request.message_id)

    if not expect_original:
        assert replies == [None, None]
    else:
        expected = sample["receipt"]
        for index, reply in enumerate(replies):
            assert reply is not None and reply.message_id == request.message_id
            assert (reply.accepted, reply.code, reply.definitely_not_sent, reply.native_message_id) == (
                expected["accepted"], expected["code"], expected["definitelyNotSent"], expected["nativeMessageId"],
            )
            assert reply.duplicate == (installed_receipt or (index == 1 and expected["replayDuplicate"]))
        assert ledger.get(request.idempotency_key) == replies[-1]
    assert len(booted.daemon.gateway.calls) == (sample["pushAttempts"] if expect_push else 0)
    assert [(push["messageId"], push["targets"]) for push in booted.logs.named("send.user_push")] == (
        [(request.message_id, sample["perTarget"])] if expect_push else []
    )
    assert sorted(stored(app, request.message_id)) == sample["queueTables"]
    if installed_receipt or expect_push:
        assert path.read_bytes() == frozen
    else:
        assert not path.exists()


def test_uid_relay_cannot_repeat_the_frozen_display_name_delivery(selected_peer, actor_host):
    app = selected_peer.app
    sample = json.loads((SAMPLES / "unknown.json").read_text())
    original = sample["request"]
    path = app.state_dir / "user-deliveries.json"
    frozen = (SAMPLES / "unknown-install" / path.name).read_bytes()
    with path.open("xb") as stream:
        stream.write(frozen)
    ledger = UserDeliveryLedger(path, clock_ms=lambda: FROZEN_MS)
    request = replace(_request_from_installation(original), owner=app._bound_inbox_uid())
    receiver = _installed_receiver(app, ledger)
    actor = UserDeliveryActor(receiver, actor_host=actor_host)
    endpoint = ZenohUserDeliveryEndpoint(selected_peer.net, actor, keys=selected_peer.keys)
    transport = ZenohUserDeliveryTransport(selected_peer.net, keys=selected_peer.keys, receipt_timeout=1)
    try:
        retired = replace(request, owner=original["target"].removeprefix("user:"))
        assert transport.deliver(retired).code == ipc_errors.USER_DELIVERY_TIMEOUT
        reply = transport.deliver(request)
        assert not reply.accepted and not reply.definitely_not_sent
        assert reply.native_message_id is None and reply.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        historical = ledger.by_message_id(original["messageId"])
        assert historical is not None and historical.code == sample["receipt"]["code"]
        assert selected_peer.gateway.count() == 0
        assert path.read_bytes() == frozen

        fresh = replace(request, message_id="m-new-uid", idempotency_key="new-uid")
        delivered = transport.deliver(fresh)
        assert delivered.accepted and delivered.native_message_id == "posted-1"
        assert transport.deliver(fresh) == replace(delivered, duplicate=True)
        assert selected_peer.gateway.count() == 1
    finally:
        endpoint.close()
