"""Adapter delivery, replay and failure across display-name and signed UID receivers."""


from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

import pytest
from unittest.mock import Mock

from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkApiError, LarkSdkError
from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.messaging.inbox_surface.send_targets import user
from mobe.core.engine import AdmissionResult
from mobe.core.domain.messaging.user_delivery.actor import UserDeliveryActor
from mobe.core.edge.adapters.storage.user_delivery.ledger import UserDeliveryLedger
from mobe.core.runtime.ports.interface import UserDeliveryRequest
from mobe.core.domain.messaging.user_delivery.receiver import NO_USER_AGENT_TARGET_MESSAGE, ReceiverUserDelivery
from mobe.kernel import ipc_errors
from tests.daemon.conversations.user_target.user_target_support import boot_with_user_agent
from tests.support.golden.app import ADAPTER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import (
    edit_gateway,
    fail_chats,
    install_cell,
    user_agent_cell,
)

from tests.support.user_cell.handoff_peer import IDENTITY
from tests.support.user_cell.serving import selected_peer as selected_peer

UID = IDENTITY.authority.removeprefix("user:")
DM, GROUP = "oc_dm_chat", "oc_group_chat"
SENDER = "agent:bob:bob-mac:helper"


def _receiver(app, state_dir=None, *, owns=None):
    return ReceiverUserDelivery(
        node_id=app.state_dir.name, ledger=UserDeliveryLedger((state_dir or app.state_dir) / "user-deliveries.json"),
        owns=owns or (lambda owner: user.accepts_owner_copy(app, owner)),
        owner_push=lambda request: user.push_owner_copy(app, request),
        owner_receipt=lambda request: user.original_owner_copy(app, request),
    )


def _request(owner=UID, key="xo-1"):
    return UserDeliveryRequest(
        message_id=f"m-{key}", idempotency_key=key, owner=owner, sender=SENDER,
        message="hello from bob", conversation_id="conv-xo", attempt_id=key,
    )


def _booted(golden_daemon: Any, monkeypatch: pytest.MonkeyPatch, **cell: Any) -> Any:
    booted = boot_with_user_agent(golden_daemon, monkeypatch)
    edit_gateway(booted.app, defaultRoute="dm")
    members = cell.pop("members", {"im": ADAPTER})
    document = user_agent_cell(booted.app, members, **cell)
    install_cell(booted.app, document)
    booted.cell = document
    return booted


def _installed_name_receiver(scenario, golden_daemon, monkeypatch, state_dir):
    cell = {}
    if scenario == "empty":
        cell["members"] = {}
    elif scenario == "two-chats":
        cell["connections"] = (
            {"from": "im", "on": "user", "to": "im", "route": "group"},
            {"from": "im", "on": "user", "to": "im", "route": "dm"},
        )
    booted = _booted(golden_daemon, monkeypatch, **cell)
    app = booted.app
    gateway = booted.daemon.gateway
    receiver = _receiver(app, state_dir)
    if scenario == "refused":
        fail_chats(gateway, monkeypatch, {DM: LarkApiError("send message", 230002, "refused")})
    elif scenario in ("unknown", "two-chats"):
        chat = DM if scenario == "unknown" else GROUP
        fail_chats(gateway, monkeypatch, {chat: LarkSdkError("returned no message id")})
    elif scenario == "unreadable":
        lookup = app._cell_runtime.lookup
        monkeypatch.setattr(app._cell_runtime, "lookup", lambda key: None if key == booted.cell.cell_id else lookup(key))
        receiver = _receiver(app, state_dir, owns=lambda owner: owner == app.owner)
    elif scenario == "interrupted":
        monkeypatch.setattr(user, "fold_outcomes", Mock(side_effect=RuntimeError("interrupted after post")))
    return booted, receiver


_REFUSED_TARGET = (False, ipc_errors.TARGET_UNRESOLVED, True, None)
_UNAVAILABLE = (False, ipc_errors.USER_DELIVERY_UNAVAILABLE, True, None)
_NOT_SENT = (False, ipc_errors.USER_DELIVERY_FAILED, True, None)
_UNCERTAIN = (False, ipc_errors.USER_DELIVERY_FAILED, False, None)


@pytest.mark.parametrize(("scenario", "outcome", "calls", "recorded", "reason"), [
    ("direct", (True, None, False, "om-route-1"), [(DM, "")], True, None),
    ("empty", _REFUSED_TARGET, [], False, NO_USER_AGENT_TARGET_MESSAGE),
    ("refused", _NOT_SENT, [(DM, ""), (DM, "")], False, None),
    ("unknown", _UNCERTAIN, [(DM, "")], True, "not attempted again"),
    ("two-chats", (True, None, False, "om-route-2"), [(GROUP, "group"), (DM, "dm")], True, None),
    ("unreadable", _UNAVAILABLE, [], False, "cannot be read"),
    ("interrupted", _UNCERTAIN, [(DM, "")], True, "not attempted again"),
])
def test_installed_display_name_delivery_after_receiver_restart(
    scenario, outcome, calls, recorded, reason, golden_daemon, monkeypatch, tmp_path,
):
    booted, receiver = _installed_name_receiver(scenario, golden_daemon, monkeypatch, tmp_path)
    request = _request(booted.app.owner)
    first = receiver.handle(request)
    assert (first.accepted, first.code, first.definitely_not_sent, first.native_message_id) == outcome
    assert not first.duplicate
    if reason is not None:
        assert reason in first.message
    if reason == NO_USER_AGENT_TARGET_MESSAGE:
        assert first.message == NO_USER_AGENT_TARGET_MESSAGE
        assert "user proxy" not in first.message and "user-proxy" not in first.message

    restarted = _receiver(booted.app, tmp_path, owns=receiver.owns)
    assert restarted.ledger.get(request.idempotency_key) == (first if recorded else None)
    replay = restarted.handle(replace(request, attempt_id="retry"))
    assert replay == replace(first, duplicate=recorded)
    assert restarted.ledger.by_message_id(first.message_id) == (replay if recorded else None)
    assert booted.daemon.gateway.calls == [
        (chat, f"转述自 {SENDER}：\n\nhello from bob", f"xo-1:push:{booted.cell.cell_id}:im:{route}")
        for chat, route in calls
    ]


def test_without_a_user_agent_on_the_receiving_node_the_push_answers_nothing(
    golden_daemon, monkeypatch
) -> None:
    from tests.daemon.conversations.bypass.bypass_support import boot

    app = boot(golden_daemon, monkeypatch).app

    assert app._push_owner_copy(_request(app.owner)) is None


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


@pytest.fixture
def named_relay(golden_daemon, monkeypatch):
    booted = _booted(golden_daemon, monkeypatch)
    return booted.app, booted.daemon.gateway, _request(booted.app.owner)


@pytest.fixture
def uid_relay(selected_peer):
    return selected_peer.app, selected_peer.gateway, _request()


@pytest.mark.parametrize(("fixture", "native_id"), [
    ("named_relay", "om-route-1"),
    ("uid_relay", "posted-1"),
])
def test_concurrent_retry_only_posts_once_when_the_receiver_claims_the_delivery(fixture, native_id, request, monkeypatch, actor_host):
    app, gateway, delivery = request.getfixturevalue(fixture)
    entered, release = threading.Event(), threading.Event()
    submit = Mock(wraps=gateway.send_chat)

    def slow(chat_id, text, *, idempotency_key):
        entered.set()
        assert release.wait(5)
        return submit(chat_id, text, idempotency_key=idempotency_key)

    monkeypatch.setattr(gateway, "send_chat", slow)
    actor = UserDeliveryActor(_receiver(app), actor_host=actor_host)
    try:
        assert actor.admit(delivery) is AdmissionResult.ACCEPTED
        if native_id is not None:
            assert entered.wait(4)
        assert actor.receipt(delivery.attempt_id, sender=SENDER) is None
        assert actor.admit(replace(delivery, attempt_id="retry")) is AdmissionResult.ACCEPTED
    finally:
        release.set()
        assert actor.close(5)

    first = actor.receipt(delivery.attempt_id, sender=SENDER)
    if native_id is None:
        assert first is None and actor.receipt("retry", sender=SENDER) is None
        assert not entered.is_set()
        submit.assert_not_called()
        return
    assert first is not None and first.accepted and first.native_message_id == native_id
    assert actor.receipt("retry", sender=SENDER) == replace(first, duplicate=True)
    submit.assert_called_once()
