"""Selection, delivery, and read permissions for the bound user inbox."""

import json

import pytest

from mobe.core.edge.api.request_http.config import _actor as http_principal_actor
from mobe.core.app.identity.impl.alias_resolver import (
    AliasResolver, PeopleDirectoryAliasSource, StaticAliasSource, VerifiedPeopleBinding,
)
from mobe.core.domain.messaging.dispatch.alarm import DispatchAlarm
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import boot_like_services, session
from tests.daemon.conversations.bypass.bypass_support import QUEUE_TABLES, boot, queue_rows, settle, stored
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET as TARGET, boot_with_bound_owner, bound_sender as bound_sender, pin_owner, send_bound_ipc,
)
from tests.support.golden.app import ADAPTER, ALPHA, OWNER, OWNER_UID, golden_daemon as golden_daemon


def _params(key):
    return {"from": ALPHA, "message": "hello", "summary": "hello", "idempotencyKey": key}


def test_same_subject_homes_read_the_same_default_conversation_in_both_directions(
    golden_daemon, monkeypatch, bound_sender,
):
    first = golden_daemon(node="node-1", bound_owner=True)
    second = golden_daemon(node="node-2", bound_owner=True)
    assert first.app.mobe_home != second.app.mobe_home
    _, first_recorder = boot_like_services(first, monkeypatch)
    _, second_recorder = boot_like_services(second, monkeypatch)
    inbound = bound_sender(first.app, {**_params("agent-to-owner"), **session(ALPHA)})
    origin = "ipc" if bound_sender is send_bound_ipc else "daemon"
    outbound = second.app.handle("message.send", {
        "from": TARGET, "to": [ALPHA], "summary": "hello", "message": "hello", "idempotencyKey": "owner-to-agent",
    }, _trusted_message_origin=origin)

    assert inbound["conversationId"] == outbound["conversationId"]
    for daemon, recorder, sent, sender, recipient in (
        (first, first_recorder, inbound, ALPHA, TARGET),
        (second, second_recorder, outbound, TARGET, ALPHA),
    ):
        assert sent["deliveries"][0]["accepted"]
        assert not recorder.run_once().failed
        history = daemon.app.handle("message.history", {
            "from": TARGET, "conversationId": sent["conversationId"],
        }, _trusted_message_origin=origin)
        entry, = history["entries"]
        assert (entry["messageId"], entry["from"], entry["to"]) == (sent["messageId"], sender, recipient)


def test_durable_local_receipt_and_history_survive_owner_rename(golden_daemon, monkeypatch):
    booted = boot(golden_daemon, monkeypatch)
    app = booted.app
    pin_owner(app, monkeypatch)

    def send(selection, key):
        return app._send_local_user_message(selection, {**_params(key), "from": f"adapter:lark:{ADAPTER}"})

    first = send(OWNER, "same-operation")
    entry, = first["deliveries"]
    assert entry["target"] == TARGET and entry["accepted"] and not entry["queued"]
    assert "pushed" not in entry
    assert stored(app, entry["messageId"])["inbox"]["recipient"] == TARGET
    assert settle(booted).sources(entry["messageId"]) == ["inbox", "sender_copies"]
    assert not app._inbox.pending_messages(TARGET)

    pin_owner(app, monkeypatch, "renamed")
    for choice in ("renamed", TARGET):
        replay = send(choice, "same-operation")
        assert replay["deliveries"] == first["deliveries"]
    second = send("renamed", "another-operation")
    assert second["conversationId"] == first["conversationId"]
    assert second["messageId"] != first["messageId"]
    with pytest.raises(DaemonRequestError) as error:
        app._send_local_user_message(OWNER, _params("old-name"))
    assert error.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not booted.daemon.user_delivery.requests


@pytest.mark.parametrize("choice", ["guest-12345678", "user:u.invalid", "user:u.ou_" + "a" * 32, "user:op"])
def test_unresolved_selection_has_no_delivery(golden_daemon, monkeypatch, choice):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    peer = PeopleDirectoryAliasSource(
        lambda: [{"user": choice}], verify=lambda row: VerifiedPeopleBinding(choice, OWNER_UID),
    )
    monkeypatch.setattr(booted.app, "_alias_resolver", AliasResolver(StaticAliasSource(), sources=[peer]))
    with pytest.raises(DaemonRequestError) as error:
        booted.app._send_local_user_message(choice, _params("refused"))
    assert error.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not booted.daemon.user_delivery.requests
    assert not booted.app._inbox.pending_messages(TARGET)


def test_two_verified_subjects_with_same_name_are_ambiguous(golden_daemon, monkeypatch):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    peer = PeopleDirectoryAliasSource(lambda: [{"user": OWNER}],
                                     verify=lambda row: VerifiedPeopleBinding(OWNER, "ou_" + "d" * 32))
    monkeypatch.setattr(app, "_alias_resolver", AliasResolver(StaticAliasSource(), sources=[peer]))
    with pytest.raises(DaemonRequestError) as error:
        app._send_local_user_message(OWNER, _params("ambiguous"))
    assert error.value.code == ipc_errors.AMBIGUOUS_TARGET
    assert not booted.daemon.user_delivery.requests
    assert not app._inbox.pending_messages(TARGET)


@pytest.mark.parametrize(("field", "value"), [("issuer", "https://other.test"),
                                             ("userId", "ou_" + "c" * 32), ("owner", "other")])
def test_pinned_identity_mismatch_refuses_even_an_exact_uid(golden_daemon, monkeypatch, field, value):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    settings = app.mobe_home / "settings.json"
    data = json.loads(settings.read_text())
    data["homeAccount"][field] = value
    settings.write_text(json.dumps(data))
    with pytest.raises(DaemonRequestError) as error:
        app._send_local_user_message(TARGET, _params("wrong-pin"))
    assert error.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not booted.daemon.user_delivery.requests
    assert not app._inbox.pending_messages(TARGET)


def test_uid_send_records_once_and_replays_the_original_receipt(golden_daemon, monkeypatch, bound_sender):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    params = {**_params("public"), **session(ALPHA)}
    first = bound_sender(app, params)
    entry, = first["deliveries"]
    assert entry["target"] == TARGET and entry["accepted"] and not entry["queued"]
    assert stored(app, entry["messageId"])["inbox"]["recipient"] == TARGET
    assert settle(booted).sources(entry["messageId"]) == ["inbox", "sender_copies"]
    assert bound_sender(app, params)["deliveries"] == first["deliveries"]
    assert not booted.daemon.user_delivery.requests


@pytest.mark.parametrize("legacy", ["user:" + OWNER, "user:former-owner"])
def test_public_send_rejects_legacy_recipient_before_writing_any_target(golden_daemon, monkeypatch, legacy):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    before = {table: queue_rows(app, table) for table in QUEUE_TABLES}
    with pytest.raises(DaemonRequestError) as error:
        app.handle("message.send", {**_params("mixed"), "to": [TARGET, legacy]})
    assert error.value.code == ipc_errors.TARGET_UNRESOLVED
    assert error.value.data == {"target": legacy}
    assert {table: queue_rows(app, table) for table in QUEUE_TABLES} == before
    assert not booted.daemon.user_delivery.requests


def test_routine_alarm_and_report_replay_share_one_owner_receipt(golden_daemon, monkeypatch):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    alarm = DispatchAlarm(app._inbox.alarm_emitter, app._workflow_deliver_user)
    result = alarm.escalate(to=TARGET, text="timed out", reason="ROUTINE_ALARM",
                            idempotency_key="duty-1", sender=ALPHA)
    assert result.status == "delivered"
    row, = app._inbox.pending_messages(TARGET)
    assert row.sender == ALPHA
    assert app._deliver_report_to_user(TARGET, "timed out", "duty-1", ALPHA)
    assert [item.message_id for item in app._inbox.pending_messages(TARGET)] == [row.message_id]
    assert settle(booted).sources(row.message_id) == ["inbox", "sender_copies"]
    assert not app._inbox.pending_messages(TARGET)
    assert not booted.daemon.user_delivery.requests


@pytest.mark.parametrize(("address", "permanent"), [(TARGET, True), ("user:" + OWNER, True)])
def test_routine_alarm_refuses_lost_binding_or_legacy_address(golden_daemon, monkeypatch, address, permanent):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    settings = app.mobe_home / "settings.json"
    if address == TARGET:
        data = json.loads(settings.read_text())
        del data["homeAccount"]
        settings.write_text(json.dumps(data))
    alarm = DispatchAlarm(app._inbox.alarm_emitter, app._workflow_deliver_user)
    result = alarm.escalate(to=address, text="timed out", reason="ROUTINE_ALARM",
                            idempotency_key="refused", sender=ALPHA)
    assert result.status == "failed" and result.permanent is permanent
    assert not app._inbox.pending_messages(TARGET)
    assert not booted.daemon.user_delivery.requests


def test_local_socket_history_requires_the_current_bound_uid(golden_daemon, monkeypatch, bound_sender):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    settings = app.mobe_home / "settings.json"
    sent = bound_sender(app, {**_params("uid-history"), **session(ALPHA)})
    settle(booted)

    def history(participant):
        return app.handle("message.history", {"from": participant, "conversationId": sent["conversationId"]},
                          _trusted_message_origin="ipc")

    entry, = history(TARGET)["entries"]
    assert (entry["messageId"], entry["to"]) == (sent["messageId"], TARGET)
    with pytest.raises(DaemonRequestError) as foreign:
        history("user:u.ou_" + "d" * 32)
    assert foreign.value.code == ipc_errors.SENDER_NOT_AUTHENTICATED
    data = json.loads(settings.read_text())
    del data["homeAccount"]
    settings.write_text(json.dumps(data))
    with pytest.raises(DaemonRequestError) as unbound:
        history(TARGET)
    assert unbound.value.code == ipc_errors.SENDER_NOT_AUTHENTICATED


def test_uid_send_refuses_lost_binding_without_remote_fallback(golden_daemon, monkeypatch, bound_sender):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    settings = app.mobe_home / "settings.json"
    data = json.loads(settings.read_text())
    del data["homeAccount"]
    settings.write_text(json.dumps(data))
    with pytest.raises(DaemonRequestError) as error:
        bound_sender(app, {**_params("lost"), **session(ALPHA)})
    assert error.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not booted.daemon.user_delivery.requests
    assert not app._inbox.pending_messages(TARGET)


def test_public_uid_send_uses_exactly_one_delivery_path(golden_daemon, monkeypatch):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    answer = send_bound_ipc(app, {**_params("public"), **session(ALPHA)})
    delivery, = answer["deliveries"]
    assert answer["ok"] and delivery["accepted"] and delivery["target"] == TARGET
    message_id = delivery["messageId"]
    inbox = [(row.message_id, row.sender) for row in app._inbox.pending_messages(TARGET)]
    relay = [(request.message_id, request.sender) for request in booted.daemon.user_delivery.requests]
    assert (inbox, relay) == ([(message_id, ALPHA)], [])


def test_operator_reads_before_and_after_binding_with_original_endpoints(golden_daemon, monkeypatch):
    booted = boot(golden_daemon, monkeypatch)
    app = booted.app
    operator = f"user:{OWNER}"
    params = {"from": operator, "to": [ALPHA], "conversationId": "across-cutover",
              "message": "recorded by operator", "summary": "recorded by operator"}
    old = app.handle("message.send", {**params, "idempotencyKey": "old-operator-message"})
    pin_owner(app, monkeypatch)
    new = app.handle("message.send", {**params, "idempotencyKey": "bound-operator-message"})
    assert http_principal_actor(operator, OWNER).encode() == b"user:op"
    expected_senders = {old["messageId"]: operator, new["messageId"]: TARGET}
    for reader in (operator, TARGET):
        page = app.handle("message.history", {"from": reader, "conversationId": params["conversationId"]},
                          _trusted_message_origin="ipc")
        expected = {message_id: sender for message_id, sender in expected_senders.items()
                    if reader == operator or sender == reader}
        assert {row["messageId"]: row["from"] for row in page["entries"]} == expected
        assert len(page["entries"]) == len(expected)


@pytest.mark.parametrize("legacy_agent", [False, True])
def test_pending_uid_receipts_survive_binding_loss_and_retry_eviction(golden_daemon, monkeypatch, legacy_agent):
    from mobe.core.domain.messaging.conversations.record import recorder as recorder_module

    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=legacy_agent)
    app = booted.app
    settings = app.mobe_home / "settings.json"
    settle(booted)
    ids = {
        app._send_local_user_message(TARGET, {**_params(key), "from": f"adapter:lark:{ADAPTER}"})["messageId"]
        for key in ("before-logout-a", "before-logout-b")
    }
    monkeypatch.setattr(recorder_module, "OBSERVER_RETRY_MAX", 1)
    original = settings.read_bytes()
    with monkeypatch.context() as unbound:
        unbound.setattr(app, "user_id", "ou_" + "d" * 32)
        settings.write_text("{}")
        for _ in range(recorder_module.OBSERVER_ATTEMPT_MAX + 2):
            booted.recorder.run_once()
            assert {row.message_id for row in app._inbox.pending_messages(TARGET)} == ids
            assert len(booted.recorder._observe_retry) <= 1

    settings.write_bytes(original)
    settle(booted)
    assert not app._inbox.pending_messages(TARGET)
    assert not booted.recorder._observe_retry
