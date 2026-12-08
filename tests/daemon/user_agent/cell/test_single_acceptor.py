"""A broadcast returns a receipt only from a responsible receiving home."""


from __future__ import annotations

from contextlib import closing
from dataclasses import replace
import sqlite3
from unittest.mock import Mock, call

import pytest

from mobe.core.domain.messaging.user_delivery.actor import UserDeliveryActor
from mobe.core.edge.adapters.storage.user_delivery.ledger import UserDeliveryLedger
from mobe.core.runtime.ports.interface import UserDeliveryResult
from mobe.core.domain.messaging.user_delivery.receiver import ReceiverUserDelivery
from mobe.core.app.application.messaging.inbox_surface.send_targets import user
from mobe.core.domain.cells.model import CellMember
from mobe.core.domain.cells.ports import CellSpec
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
from mobe.kernel import ipc_errors
from mobe.core.engine import AdmissionResult
from tests.support.golden.app import ADAPTER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import edit_gateway, install_cell, user_agent_cell

from tests.daemon.onboarding.wire.wire_support import commit_test_account
from tests.daemon.user_agent.cell.test_cross_owner_receive import (
    UID, _booted, _receiver as _app_receiver, _request as _uid_request,
)
from tests.support.user_cell.handoff_peer import IDENTITY, SUB
from tests.support.user_cell.serving import selected_peer as selected_peer

DM = "oc_dm_chat"
SENDER = "agent:bob:bob-mac:helper"


def _install_claim(scenario, request, monkeypatch):
    if scenario == "selected":
        peer = request.getfixturevalue("selected_peer")
        return peer.app, peer.gateway
    golden_daemon = request.getfixturevalue("golden_daemon")
    options = {"members": {}} if scenario == "empty" else {}
    booted = _booted(golden_daemon, monkeypatch, **options)
    app = booted.app
    if scenario == "nonadapter":
        cell = replace(booted.cell, members=(*booted.cell.members, CellMember("w", "worker")))
        install_cell(app, cell)
    elif scenario == "unreadable-cell":
        monkeypatch.setattr(app._cell_runtime, "lookup", Mock(side_effect=OSError("unreadable cell")))
    elif scenario == "unreadable-agents":
        monkeypatch.setattr(app.agents, "list", Mock(side_effect=OSError("unreadable agents")))
    return app, booted.daemon.gateway


@pytest.mark.parametrize(("scenario", "owner", "native", "warning"), [
    ("direct", "op", "om-route-1", None),
    ("direct", "bob", None, None),
    ("direct", "OPx", None, None),
    ("direct", "", None, None),
    ("empty", "op", None, None),
    ("empty", "bob", None, None),
    ("nonadapter", "op", None, {"reason": "cell-unavailable"}),
    ("unreadable-cell", "op", None, {"reason": "cell-unavailable"}),
    ("unreadable-agents", "op", None, {"reason": "cell-unavailable", "errorType": "OSError"}),
    ("selected", UID, "posted-1", None),
    ("selected", "u.99999999-9999-4999-8999-999999999999", None, None),
])
def test_broadcast_only_claims_and_posts_at_the_responsible_home(
    scenario, owner, native, warning, request, monkeypatch, actor_host,
):
    app, gateway = _install_claim(scenario, request, monkeypatch)
    log = Mock()
    monkeypatch.setattr(app, "_log", log, raising=False)
    receiver = _app_receiver(app)
    assert receiver.owns(owner) == (native is not None)
    refused = [item for item in log.call_args_list if item.args[2] == "user-delivery.not-accepted"]
    assert refused == ([call("warn", "user-delivery", "user-delivery.not-accepted", owner=owner, **warning)]
                       if warning else [])
    push = Mock(wraps=receiver.owner_push)
    receiver.owner_push = push
    submit = Mock(wraps=gateway.send_chat)
    monkeypatch.setattr(gateway, "send_chat", submit)
    delivery = _uid_request(owner)
    receipts = []
    for attempt in ("first", "retry"):
        actor = UserDeliveryActor(receiver, actor_host=actor_host)
        try:
            assert actor.admit(replace(delivery, attempt_id=attempt)) is AdmissionResult.ACCEPTED
        finally:
            assert actor.close(5)
        receipts.append(actor.receipt(attempt, sender=delivery.sender))
    if native is None:
        assert receipts == [None, None]
        assert receiver.ledger.get(delivery.idempotency_key) is None
        push.assert_not_called()
        submit.assert_not_called()
    else:
        original = UserDeliveryResult(delivery.message_id, True, native_message_id=native)
        assert receipts == [original, replace(original, duplicate=True)]
        assert push.call_count == submit.call_count == 1
        assert push.call_args.args[0].idempotency_key == delivery.idempotency_key
        assert submit.call_args.args[0] == ("fixture-private" if scenario == "selected" else DM)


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
    from mobe.core.domain.messaging.user_delivery.actor import DeliveryPrepared, PrepareDelivery

    receiver = ReceiverUserDelivery(
        node_id="n", ledger=UserDeliveryLedger(tmp_path / "d.json"),
        owner_push=lambda request: None, owns=lambda owner: owner == "alice",
    )
    actor = UserDeliveryActor(receiver, actor_host=actor_host)
    try:
        class Command:
            request = _uid_request("alice")

        assert actor._execute(PrepareDelivery(Command)) == DeliveryPrepared("alice")
        Command.request = _uid_request("bob")
        assert actor._execute(PrepareDelivery(Command)) == DeliveryPrepared(None)
    finally:
        assert actor.close(3)


def _admit_once(app, request, actor_host):
    actor = UserDeliveryActor(_app_receiver(app), actor_host=actor_host)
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

    delivery = _uid_request()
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
    request = _uid_request()
    original = _admit_once(app, request, actor_host)
    assert original.accepted and original.native_message_id == "posted-1"
    gateway, = app.load_persistent_configuration().channels.gateways
    gateway.routes = ()
    assert not user.accepts_owner_copy(app, UID)

    assert _admit_once(app, replace(request, attempt_id="retry"), actor_host) == replace(original, duplicate=True)
    assert _admit_once(app, replace(request, sender="another-sender"), actor_host) is None
    assert _admit_once(app, _uid_request(key="new"), actor_host) is None
    assert selected_peer.gateway.count() == 1


def test_unreadable_signed_history_prevents_a_second_post(selected_peer, monkeypatch, actor_host):
    app = selected_peer.app
    request = _uid_request()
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


@pytest.mark.parametrize("owner", ["demo", "user:demo", "u.99999999-9999-4999-8999-999999999999", ""])
def test_foreign_uid_or_legacy_name_gets_no_receipt_even_on_selected_device(selected_peer, actor_host, owner):
    app = selected_peer.app
    from mobe.core.app.application import DaemonApplication

    app._legacy_delivery_allowed = lambda: DaemonApplication._legacy_delivery_allowed(app)
    assert not user.accepts_owner_copy(app, owner)
    assert user.original_owner_copy(app, _uid_request(owner)) is None
    assert _admit_once(app, _uid_request(owner), actor_host) is None
    assert selected_peer.gateway.count() == 0


def test_paired_receiver_cannot_reopen_the_old_group_after_losing_its_route(
    selected_peer, golden_daemon, monkeypatch, actor_host,
):
    selected = selected_peer
    app = selected.app
    from mobe.core.app.application import DaemonApplication
    from tests.support.golden import app as golden

    monkeypatch.setattr(golden, "OWNER", app.owner)
    old = golden_daemon(user_agent=True)
    app._legacy_delivery_allowed = lambda: DaemonApplication._legacy_delivery_allowed(app)
    old_cell = user_agent_cell(old.app, {"im": ADAPTER}, connections=(
        {"from": "im", "on": "user", "to": "im", "route": "group"},
        {"from": "im", "on": "user", "to": "im", "route": "dm"},
    ))
    monkeypatch.setattr(app, "agents", old.app.agents, raising=False)
    installed = selected.runtime.ensure(CellSpec(
        kind=old_cell.kind, binding=old_cell.binding, scope=old_cell.scope, name=old_cell.name,
        members=old_cell.members, params=old_cell.params,
    ))
    assert app.agents.get(USER_AGENT_NAME).owner == app.owner
    assert selected.runtime.lookup(old_cell.cell_id) == installed
    assert not user.accepts_owner_copy(app, app.owner)
    delivery = _uid_request()
    assert _admit_once(app, delivery, actor_host).native_message_id == "posted-1"
    gateway, = app.load_persistent_configuration().channels.gateways
    gateway.routes = ()
    assert not user.accepts_owner_copy(app, app.owner)
    assert _admit_once(app, replace(delivery, owner=app.owner, attempt_id="alias"), actor_host) is None
    assert _admit_once(app, replace(delivery, attempt_id="retry"), actor_host).native_message_id == "posted-1"
    assert selected.gateway.count() == 1
    assert old.gateway.calls == []

    with closing(sqlite3.connect(app.state_dir / "user-device-pairing.sqlite3")) as db:
        with db:
            updated = db.execute("UPDATE owner_pairing SET record = ? WHERE slot = 1", ("invalid record",))
            assert updated.rowcount == 1
    assert not user.accepts_owner_copy(app, app.owner)
    assert user.push_owner_copy(app, replace(delivery, owner=app.owner, attempt_id="after-corruption")) is None
    assert selected.gateway.count() == 1
