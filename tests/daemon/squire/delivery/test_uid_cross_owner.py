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
from tests.daemon.onboarding.wire.wire_support import commit_test_account
from tests.support.golden.app import ADAPTER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import edit_gateway, install_cell, user_agent_cell
from tests.support.user_cell.handoff_peer import IDENTITY, SUB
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


def _admit_once(app, request, actor_host):
    actor = UserDeliveryActor(_receiver(app), actor_host=actor_host)
    try:
        assert actor.admit(request) is AdmissionResult.ACCEPTED
    finally:
        assert actor.close(5)
    return actor.receipt(request.attempt_id, sender=request.sender)


def test_same_account_with_an_old_multitarget_agent_stays_silent_on_broadcast(
    selected_peer, golden_daemon, monkeypatch, actor_host, request
):
    selected = selected_peer
    other = golden_daemon(user_agent=True)
    commit_test_account(other.app.mobe_home, owner=selected.app.owner, issuer=IDENTITY.issuer, user_id=SUB)
    monkeypatch.setattr(other.app, "owner", selected.app.owner)
    monkeypatch.setattr(other.app, "user_issuer", IDENTITY.issuer)
    monkeypatch.setattr(other.app, "user_id", SUB)
    edit_gateway(other.app, defaultRoute="group")
    install_cell(other.app, user_agent_cell(other.app, {"im": ADAPTER}, connections=(
        {"from": "im", "on": "user", "to": "im", "route": "group"},
        {"from": "im", "on": "user", "to": "im", "route": "dm"},
    )))
    other.app._start_owner_device_endpoint(selected.net, selected.keys)
    request.addfinalizer(other.app._owner_device_endpoint.close)
    assert other.app._bound_inbox_uid() == selected.app._bound_inbox_uid() == UID
    assert user.accepts_owner_copy(selected.app, UID)
    assert not user.accepts_owner_copy(other.app, UID)

    delivery = _request()
    assert _admit_once(other.app, delivery, actor_host) is None
    receipt = _admit_once(selected.app, delivery, actor_host)
    assert receipt.accepted and receipt.native_message_id == "posted-1"
    replay = replace(delivery, attempt_id="retry")
    assert _admit_once(other.app, replay, actor_host) is None
    assert _admit_once(selected.app, replay, actor_host) == replace(receipt, duplicate=True)
    assert other.gateway.calls == []
    assert selected.gateway.count() == 1


def test_unavailable_route_answers_only_for_its_original_sender_and_operation(selected_peer, actor_host):
    app = selected_peer.app
    request = _request()
    original = _admit_once(app, request, actor_host)
    assert original.accepted and original.native_message_id == "posted-1"
    gateway, = app.load_persistent_configuration().channels.gateways
    gateway.routes = ()
    assert not user.accepts_owner_copy(app, UID)

    assert _admit_once(app, replace(request, attempt_id="retry"), actor_host) == replace(original, duplicate=True)
    assert _admit_once(app, replace(request, sender="another-sender"), actor_host) is None
    assert _admit_once(app, _request(key="new"), actor_host) is None
    assert selected_peer.gateway.count() == 1


def test_unreadable_signed_history_prevents_a_second_post(selected_peer, monkeypatch, actor_host):
    app = selected_peer.app
    request = _request()
    original = _admit_once(app, request, actor_host)
    assert original.accepted

    def unreadable(_request):
        raise OSError("receipt database unreadable")

    with monkeypatch.context() as patch:
        patch.setattr(app, "_original_owner_device_copy", unreadable)
        replay = _admit_once(app, replace(request, attempt_id="uncertain"), actor_host)
    assert not replay.accepted and not replay.definitely_not_sent and replay.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert _admit_once(app, replace(request, attempt_id="restored"), actor_host) == replace(original, duplicate=True)
    assert selected_peer.gateway.count() == 1
