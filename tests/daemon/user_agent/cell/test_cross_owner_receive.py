"""Cross-owner relay uses the selected UID device and recovers its original receipt."""

from __future__ import annotations

import threading
from dataclasses import replace
from unittest.mock import Mock

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.messaging.inbox_surface.send_targets import user
from mobe.core.domain.messaging.user_delivery.actor import UserDeliveryActor
from mobe.core.domain.messaging.user_delivery.receiver import ReceiverUserDelivery
from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkApiError
from mobe.core.edge.adapters.storage.user_delivery.ledger import UserDeliveryLedger
from mobe.core.engine import AdmissionResult
from mobe.core.runtime.ports.interface import UserDeliveryRequest
from mobe.kernel import ipc_errors
from tests.support.user_cell.handoff_peer import IDENTITY
from tests.support.user_cell.serving import selected_peer as selected_peer


UID = IDENTITY.authority.removeprefix("user:")
SENDER = "agent:bob:bob-mac:helper"


def _receiver(app):
    return ReceiverUserDelivery(
        node_id=app.state_dir.name,
        ledger=UserDeliveryLedger(app.state_dir / "user-deliveries.json"),
        owns=lambda owner: user.accepts_owner_copy(app, owner),
        owner_push=lambda request: user.push_owner_copy(app, request),
        owner_receipt=lambda request: user.original_owner_copy(app, request),
    )


def _request(owner=UID, key="xo-1"):
    return UserDeliveryRequest(
        message_id=f"m-{key}", idempotency_key=key, owner=owner, sender=SENDER,
        message="hello from bob", conversation_id="conv-xo", attempt_id=key,
    )


def test_receiving_device_posts_once_and_returns_original_after_restart(selected_peer, monkeypatch):
    peer = selected_peer
    send = Mock(wraps=peer.gateway.send_chat)
    monkeypatch.setattr(peer.gateway, "send_chat", send)
    request = _request()

    first = _receiver(peer.app).handle(request)
    peer.app._owner_device_endpoint.close()
    DaemonApplication._start_owner_device_endpoint(peer.app, peer.net, peer.keys)
    again = _receiver(peer.app).handle(replace(request, attempt_id="retry"))

    assert first.accepted and first.native_message_id == "posted-1"
    assert again == replace(first, duplicate=True)
    send.assert_called_once_with("fixture-private", f"转述自 {SENDER}：\n\nhello from bob",
                                 idempotency_key=replace(request, owner=IDENTITY.authority).operation_key)
    assert peer.gateway.count() == 1


def test_missing_selected_route_can_be_retried_before_any_admission(selected_peer):
    peer = selected_peer
    gateway, = peer.app.load_persistent_configuration().channels.gateways
    routes, gateway.routes = gateway.routes, ()
    request = _request()
    receiver = _receiver(peer.app)
    try:
        failed = receiver.handle(request)
        assert not failed.accepted and failed.definitely_not_sent and failed.code == ipc_errors.TARGET_UNRESOLVED
        assert user.original_owner_copy(peer.app, request) is None
        assert peer.gateway.count() == 0
    finally:
        gateway.routes = routes

    result = receiver.handle(request)
    assert result.accepted and not result.duplicate and result.native_message_id == "posted-1"
    assert peer.gateway.count() == 1


def test_signed_provider_refusal_returns_original_without_reposting(selected_peer, monkeypatch):
    peer = selected_peer
    receiver = _receiver(peer.app)
    request = _request()
    send = Mock(side_effect=LarkApiError("send message", 230002, "fixture refusal"))
    with monkeypatch.context() as patch:
        patch.setattr(peer.gateway, "send_chat", send)
        first = receiver.handle(request)
    assert not first.accepted and first.definitely_not_sent and first.code == ipc_errors.USER_DELIVERY_FAILED
    assert receiver.handle(replace(request, attempt_id="retry")) == replace(first, duplicate=True)
    send.assert_called_once()
    assert peer.gateway.count() == 0
    assert receiver.handle(_request(key="new")).accepted and peer.gateway.count() == 1


def test_lost_native_reply_queries_original_only_and_never_reposts(selected_peer):
    peer = selected_peer
    peer.app._owner_device_endpoint.sender.session = peer.observed
    peer.gateway.lose_native_reply = True
    request = _request()
    receiver = _receiver(peer.app)

    first = receiver.handle(request)
    again = receiver.handle(replace(request, attempt_id="retry"))

    assert not first.accepted and not first.definitely_not_sent and first.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert again == replace(first, duplicate=True)
    assert peer.observed.actions == ["push", "receipt"]
    assert peer.gateway.count() == 1


def test_lost_signed_reply_recovers_original_native_id_after_one_post(selected_peer):
    peer = selected_peer
    peer.app._owner_device_endpoint.sender.session = peer.observed
    peer.observed.drop_next_reply = True
    request = _request()
    receiver = _receiver(peer.app)
    first = receiver.handle(request)
    assert first.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN and not first.definitely_not_sent

    receipt = receiver.handle(replace(request, attempt_id="retry"))
    assert receipt.accepted and receipt.duplicate and receipt.native_message_id == "posted-1"
    assert peer.observed.actions == ["push", "receipt"]
    assert peer.gateway.count() == 1


def test_slow_post_and_concurrent_retry_share_one_native_receipt(selected_peer, monkeypatch, actor_host):
    peer = selected_peer
    entered, release = threading.Event(), threading.Event()
    send_chat = peer.gateway.send_chat

    def slow(chat_id, text, *, idempotency_key):
        entered.set()
        assert release.wait(5)
        return send_chat(chat_id, text, idempotency_key=idempotency_key)

    monkeypatch.setattr(peer.gateway, "send_chat", slow)
    actor = UserDeliveryActor(_receiver(peer.app), actor_host=actor_host)
    request = _request()
    try:
        assert actor.admit(request) is AdmissionResult.ACCEPTED
        assert entered.wait(4)
        assert actor.receipt(request.attempt_id, sender=SENDER) is None
        assert actor.admit(replace(request, attempt_id="retry")) is AdmissionResult.ACCEPTED
    finally:
        release.set()
        assert actor.close(5)

    first = actor.receipt(request.attempt_id, sender=SENDER)
    assert first is not None and first.accepted and first.native_message_id == "posted-1"
    assert actor.receipt("retry", sender=SENDER) == replace(first, duplicate=True)
    assert peer.gateway.count() == 1
