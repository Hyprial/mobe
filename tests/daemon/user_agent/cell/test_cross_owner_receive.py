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
from mobe.core.domain.messaging.user_delivery.receiver import ReceiverUserDelivery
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


def test_a_remote_message_is_posted_once_through_the_user_agent_cell(
    golden_daemon, monkeypatch, tmp_path
) -> None:
    booted = _booted(golden_daemon, monkeypatch)
    app = booted.app
    receiver = _receiver(app, tmp_path)

    first = receiver.handle(_request(app.owner))
    again = receiver.handle(_request(app.owner))

    assert (first.accepted, first.native_message_id is not None) == (True, True)
    assert (again.accepted, again.duplicate) == (True, True)
    assert booted.daemon.gateway.calls == [(
        DM, f"转述自 {SENDER}：\n\nhello from bob",
        f"xo-1:push:{booted.cell.cell_id}:im:",
    )]


def test_no_user_agent_cell_target_is_refused_and_not_recorded(
    golden_daemon, monkeypatch, tmp_path
) -> None:
    from mobe.core.domain.messaging.user_delivery.receiver import NO_USER_AGENT_TARGET_MESSAGE

    booted = _booted(golden_daemon, monkeypatch, members={})
    app = booted.app
    receiver = _receiver(app, tmp_path)

    result = receiver.handle(_request(app.owner))

    assert (result.accepted, result.code) == (False, ipc_errors.TARGET_UNRESOLVED)
    assert result.message == NO_USER_AGENT_TARGET_MESSAGE
    assert "user proxy" not in result.message and "user-proxy" not in result.message
    assert receiver.ledger.get("xo-1") is None
    assert booted.daemon.gateway.calls == []


def test_all_not_sent_is_not_recorded_and_a_retry_attempts_again(
    golden_daemon, monkeypatch, tmp_path
) -> None:
    booted = _booted(golden_daemon, monkeypatch)
    app = booted.app
    receiver = _receiver(app, tmp_path)
    fail_chats(booted.daemon.gateway, monkeypatch, {DM: LarkApiError("send message", 230002, "x")})

    first = receiver.handle(_request(app.owner))
    second = receiver.handle(_request(app.owner))

    assert (first.accepted, first.code, first.definitely_not_sent) == (
        False, ipc_errors.USER_DELIVERY_FAILED, True,
    )
    assert receiver.ledger.get("xo-1") is None
    assert not second.duplicate
    assert len(booted.daemon.gateway.calls) == 2


def test_only_an_unknown_outcome_is_recorded_as_failed_and_never_posted_again(
    golden_daemon, monkeypatch, tmp_path
) -> None:
    booted = _booted(golden_daemon, monkeypatch)
    app = booted.app
    receiver = _receiver(app, tmp_path)
    fail_chats(booted.daemon.gateway, monkeypatch, {DM: LarkSdkError("returned no message id")})

    first = receiver.handle(_request(app.owner))
    second = receiver.handle(_request(app.owner))

    assert (first.accepted, first.code, first.definitely_not_sent) == (
        False, ipc_errors.USER_DELIVERY_FAILED, False,
    )
    assert "not attempted again" in str(first.message)
    assert second.duplicate is True
    assert len(booted.daemon.gateway.calls) == 1


def test_one_sent_target_of_two_is_accepted_and_recorded(golden_daemon, monkeypatch, tmp_path) -> None:
    booted = _booted(golden_daemon, monkeypatch, connections=(
        {"from": "im", "on": "user", "to": "im", "route": "group"},
        {"from": "im", "on": "user", "to": "im", "route": "dm"},
    ))
    app = booted.app
    receiver = _receiver(app, tmp_path)
    fail_chats(booted.daemon.gateway, monkeypatch, {GROUP: LarkSdkError("returned no message id")})

    result = receiver.handle(_request(app.owner))

    assert result.accepted is True
    assert receiver.ledger.get("xo-1") is not None
    assert [call[0] for call in booted.daemon.gateway.calls] == [GROUP, DM]


def test_an_unreadable_user_agent_cell_is_unavailable_and_not_recorded(
    golden_daemon, monkeypatch, tmp_path
) -> None:
    booted = _booted(golden_daemon, monkeypatch)
    app = booted.app
    receiver = _receiver(app, tmp_path, owns=lambda owner: True)
    runtime = app._cell_runtime
    lookup = runtime.lookup
    monkeypatch.setattr(
        runtime, "lookup",
        lambda cell_id: None if cell_id == booted.cell.cell_id else lookup(cell_id),
    )

    result = receiver.handle(_request(app.owner))

    assert (result.accepted, result.code, result.definitely_not_sent) == (
        False, ipc_errors.USER_DELIVERY_UNAVAILABLE, True,
    )
    assert receiver.ledger.get("xo-1") is None
    assert booted.daemon.gateway.calls == []


def test_without_a_user_agent_on_the_receiving_node_the_push_answers_nothing(
    golden_daemon, monkeypatch
) -> None:
    from tests.daemon.conversations.bypass.bypass_support import boot

    app = boot(golden_daemon, monkeypatch).app

    assert app._push_owner_copy(_request(app.owner)) is None


def test_an_unexpected_error_after_the_post_is_recorded_and_never_posted_again(
    golden_daemon, monkeypatch, tmp_path
) -> None:
    from mobe.core.app.application.messaging.inbox_surface.send_targets import user

    booted = _booted(golden_daemon, monkeypatch)
    app = booted.app
    receiver = _receiver(app, tmp_path)

    def broken_fold(outcomes: Any) -> Any:
        raise RuntimeError("fold")

    monkeypatch.setattr(user, "fold_outcomes", broken_fold)

    first = receiver.handle(_request(app.owner))
    again = receiver.handle(_request(app.owner))

    assert (first.accepted, first.code) == (False, ipc_errors.USER_DELIVERY_FAILED)
    assert first.definitely_not_sent is False
    assert receiver.ledger.get("xo-1") is not None
    assert (again.accepted, again.code) == (False, ipc_errors.USER_DELIVERY_FAILED)
    assert len(booted.daemon.gateway.calls) == 1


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
def test_slow_post_and_concurrent_retry_share_one_native_receipt(fixture, native_id, request, monkeypatch, actor_host):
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
        assert entered.wait(4)
        assert actor.receipt(delivery.attempt_id, sender=SENDER) is None
        assert actor.admit(replace(delivery, attempt_id="retry")) is AdmissionResult.ACCEPTED
    finally:
        release.set()
        assert actor.close(5)

    first = actor.receipt(delivery.attempt_id, sender=SENDER)
    assert first is not None and first.accepted and first.native_message_id == native_id
    assert actor.receipt("retry", sender=SENDER) == replace(first, duplicate=True)
    submit.assert_called_once()
