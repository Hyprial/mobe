"""Only the selected device can accept a new UID relay, including on a mixed installation."""

from dataclasses import replace

import pytest

from mobe.core.app.application.messaging.inbox_surface.send_targets import user
from mobe.core.domain.messaging.user_delivery.actor import DeliveryPrepared, PrepareDelivery, UserDeliveryActor
from mobe.core.domain.messaging.user_delivery.receiver import ReceiverUserDelivery
from mobe.core.edge.adapters.storage.user_delivery.ledger import UserDeliveryLedger
from mobe.core.engine import AdmissionResult
from mobe.kernel import ipc_errors
from tests.daemon.onboarding.wire.wire_support import commit_test_account
from tests.daemon.user_agent.cell.test_cross_owner_receive import UID, _receiver, _request
from tests.support.golden.app import ADAPTER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import edit_gateway, install_cell, user_agent_cell
from tests.support.user_cell.handoff_peer import IDENTITY, SUB
from tests.support.user_cell.serving import selected_peer as selected_peer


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
    assert _admit_once(other.app, _request(other.app.owner), actor_host) is None
    assert other.gateway.calls == []
    assert selected.gateway.count() == 1


@pytest.mark.parametrize("owner", ["demo", "user:demo", "u.99999999-9999-4999-8999-999999999999", ""])
def test_foreign_uid_or_legacy_name_gets_no_receipt_even_on_selected_device(selected_peer, actor_host, owner):
    app = selected_peer.app
    assert not user.accepts_owner_copy(app, owner)
    assert user.original_owner_copy(app, _request(owner)) is None
    assert _admit_once(app, _request(owner), actor_host) is None
    assert selected_peer.gateway.count() == 0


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


def test_receiver_owns_is_exactly_the_injected_predicate(tmp_path) -> None:
    seen: list[str] = []

    def owns(owner: str) -> bool:
        seen.append(owner)
        return owner == "alice"

    receiver = ReceiverUserDelivery(
        node_id="n", ledger=UserDeliveryLedger(tmp_path / "d.json"),
        owner_push=lambda request: None, owns=owns,
    )

    assert receiver.owns("alice") is True
    assert receiver.owns("bob") is False
    assert seen == ["alice", "bob"]
    assert not hasattr(receiver, "profiles")


def test_prepare_delivery_passes_the_owner_through_without_profiles(
    tmp_path, actor_host
) -> None:
    receiver = ReceiverUserDelivery(
        node_id="n", ledger=UserDeliveryLedger(tmp_path / "d.json"),
        owner_push=lambda request: None, owns=lambda owner: owner == "alice",
    )
    actor = UserDeliveryActor(receiver, actor_host=actor_host)
    try:
        class Command:
            request = _request("alice")

        assert actor._execute(PrepareDelivery(Command)) == DeliveryPrepared("alice")
        Command.request = _request("bob")
        assert actor._execute(PrepareDelivery(Command)) == DeliveryPrepared(None)
    finally:
        assert actor.close(3)
