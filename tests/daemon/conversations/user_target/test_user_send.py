"""Receipts and recorded conversation ends for an owner on an existing installation."""

import pytest

from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import session, send
from tests.daemon.conversations.bypass.bypass_support import boot, settle, stored
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET, boot_with_bound_owner, boot_with_user_agent,
    pin_owner, record_ends, user_agent_id_address,
)
from tests.support.golden.app import ADAPTER, ALPHA, OWNER_USER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import edit_gateway, install_cell, push_cell

DEFAULT_ALPHA_USER = "dc.274nyuw5e3t2r2mjhevbzyqpse"
DEFAULT_ALPHA_UID = "dc.xxivgiv5cp3erx6hpp555mvvwa"
FORMER_USER_AGENT_ID = "a.vataro664zkhlfnya2ubzymqxq"


@pytest.fixture(params=[
    (BOUND_TARGET, DEFAULT_ALPHA_UID, 1, "ipc"),
    (BOUND_TARGET, DEFAULT_ALPHA_UID, 1, "local"),
])
def owner_send(golden_daemon, monkeypatch, request):
    target, conversation, posts, entry = request.param
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app

    def submit(key, text="owner note"):
        params = {**session(ALPHA), "summary": "note", "message": text, "idempotencyKey": key}
        if entry == "ipc":
            return app.handle("message.send", {**params, "to": [target]}, _trusted_message_origin="ipc")
        return app._send_local_user_message(target, params)

    return booted, target, conversation, posts, submit


def test_the_owner_receipt_preserves_the_record_ends_and_copy_keys(owner_send):
    booted, target, _, posts, submit = owner_send
    app = booted.app
    edit_gateway(app, defaultRoute="dm")
    alpha = app.agents.require("alpha")
    cell = push_cell(alpha, {alpha.uri: ("harness", None), "im": ("adapter", ADAPTER)})
    install_cell(app, cell)
    answer = submit("copy-operation")
    delivery, = answer["deliveries"]
    assert (delivery["target"], delivery["accepted"], delivery["queued"], delivery["pushed"], delivery["via"]) == (
        target, True, False, True, "cell",
    )
    mid = answer["messageId"]
    assert mid == delivery["messageId"] and "receiverAdapter" not in delivery
    assert {table: (row["sender"], row["recipient"]) for table, row in stored(app, mid).items()} == {
        "inbox": (ALPHA, target), "sender_copies": (ALPHA, target),
    }
    replay = submit("copy-operation")
    assert replay["messageId"] == mid and replay["deliveries"] == [delivery]
    keys = [key for _, _, key in booted.daemon.gateway.calls]
    expected_key = f"copy-operation:{target}:push:{cell.cell_id}:im:"
    assert keys == [expected_key] * posts
    assert not booted.daemon.user_delivery.requests
    assert settle(booted).sources(mid) == ["inbox", "sender_copies"]
    assert record_ends(app, mid) == {("inbox", ALPHA, target), ("sender_copies", ALPHA, target)}
    assert not app._inbox.pending_messages(target)


def test_default_conversation_and_participant_identity(owner_send):
    booted, target, expected, _, submit = owner_send
    app = booted.app
    to_user = submit("default-to-owner")
    from_user = app.handle("message.send", {
        "from": target, "to": [ALPHA], "message": "from owner", "summary": "from owner", "idempotencyKey": "from-owner",
    }, _trusted_message_origin="ipc")
    assert to_user["conversationId"] == from_user["conversationId"] == expected
    assert to_user["deliveries"][0]["conversationId"] == expected
    settle(booted)
    heads = app.handle("conversations.list", session(ALPHA))["conversations"]
    assert [(h["peer"], h["kind"], h["messages"]) for h in heads if h["legacyConversationId"] == expected] == [
        (target, "user", 2)
    ]


def test_an_unconfigured_platform_copy_preserves_the_recorded_send(owner_send):
    booted, _, _, _, submit = owner_send
    answer = submit("unconfigured")
    delivery, = answer["deliveries"]
    assert answer["ok"] and (delivery["accepted"], delivery["queued"], delivery["pushed"]) == (True, False, False)
    assert delivery["pushCode"] == ipc_errors.TARGET_UNRESOLVED
    assert settle(booted).sources(delivery["messageId"]) == ["inbox", "sender_copies"]


def _default_send(app, key, *, to):
    return app.handle("message.send", {
        **session(ALPHA), "to": [to], "summary": key, "message": key, "idempotencyKey": key,
    })


@pytest.mark.parametrize("address", ["agent:op:node-9:mobe-user", "agent:op:node-1:mobe-user", "local-id", "mobe-user"])
def test_address_of_an_installed_user_agent(golden_daemon, monkeypatch, address):
    app = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True).app
    if address == "local-id":
        address = user_agent_id_address(app)
        assert address.startswith("agent:op:node-1:a.")
    with pytest.raises(DaemonRequestError) as refused:
        _default_send(app, "via-instance", to=address)
    assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not app._inbox.pending_messages(BOUND_TARGET)


@pytest.mark.parametrize(("target", "code"), [
    (OWNER_USER, ipc_errors.TARGET_UNRESOLVED),
    (BOUND_TARGET, ipc_errors.DISPATCH_ROLE_MISMATCH),
])
def test_role_carrying_message_to_the_owner_is_refused(golden_daemon, monkeypatch, target, code):
    booted = boot_with_user_agent(golden_daemon, monkeypatch)
    params = {**session(ALPHA), "to": [target], "summary": "s", "message": "do it",
              "idempotencyKey": "key-role", "role": "execute"}

    with pytest.raises(DaemonRequestError) as refused:
        booted.app.handle("message.send", params)

    assert refused.value.code == code
    assert booted.daemon.user_delivery.requests == []


@pytest.mark.parametrize("which", ["former-derived", "this-machines-id"])
def test_pending_merge_another_machines_user_agent_id_form_is_an_ordinary_target(
    golden_daemon, monkeypatch, which
) -> None:
    """Pinned for the later merge step: no text rule maps an id form to the owner.

    Another machine's instance is recognised by its name form only, so its id
    form (the one an older build derived, or an id equal to this machine's
    own) is sent like any other remote agent address: never to ``user:op``.
    """

    booted = boot_with_user_agent(golden_daemon, monkeypatch)
    app = booted.app
    address = (f"agent:op:node-9:{FORMER_USER_AGENT_ID}" if which == "former-derived"
               else user_agent_id_address(app, "node-9"))

    answer = _default_send(app, f"other-{which}", to=address)

    assert [delivery["target"] for delivery in answer["deliveries"]] == [address]
    assert answer["conversationId"] != DEFAULT_ALPHA_USER


def test_without_a_local_user_agent_the_send_is_refused(golden_daemon, monkeypatch) -> None:
    """I7a: nothing is queued and there is no user agent cell to push through."""

    booted = boot(golden_daemon, monkeypatch)

    with pytest.raises(DaemonRequestError) as refused:
        send(booted.app, ALPHA, OWNER_USER, "nowhere")

    assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
    assert booted.daemon.user_delivery.requests == []


@pytest.mark.parametrize("transport", [True, False])
@pytest.mark.parametrize("other", ["someone-else", "u.ou_" + "c" * 32])
def test_a_legacy_agent_cannot_push_instead_of_admitted_delivery(golden_daemon, monkeypatch, other, transport):
    booted = boot_with_user_agent(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    if not transport:
        monkeypatch.setattr(booted.app, "_user_delivery", None)
    with pytest.raises(DaemonRequestError) as refused:
        send(booted.app, ALPHA, "user:" + other, "other-owner")
    assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not booted.daemon.user_delivery.requests
    assert not booted.app._inbox.outbox_items()


@pytest.mark.parametrize("transport", [True, False])
def test_inbound_adapter_preserves_platform_transport(golden_daemon, monkeypatch, transport):
    booted = boot_with_user_agent(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    other = "u.ou_" + "c" * 32
    target = "user:" + other
    params = {"from": "adapter:golden-lark", "to": [target], "summary": "event", "message": "other-owner"}
    if not transport:
        monkeypatch.setattr(booted.app, "_user_delivery", None)
        with pytest.raises(DaemonRequestError) as refused:
            booted.app.handle("message.send", params)
        assert refused.value.code == ipc_errors.USER_DELIVERY_UNAVAILABLE
        assert refused.value.data["target"] == target
        assert not booted.daemon.user_delivery.requests
        return
    answer = booted.app.handle("message.send", params)
    delivery, = answer["deliveries"]
    assert "pushed" not in delivery and delivery["receiverAdapter"]
    assert stored(booted.app, delivery["messageId"]) == {}
    request, = booted.daemon.user_delivery.requests
    assert request.owner == other


def test_key_lookup_and_status_answer_for_a_message_to_the_owner(owner_send) -> None:
    """``message.status`` speaks of the queue only: this node's inbox received
    the row, the answer a local agent target gets.  Whether the owner push
    went out is the send result's ``pushed``."""

    booted, _, _, _, submit = owner_send
    app = booted.app
    operation = "lookup-operation-key-0001"
    answer = submit(operation, "look me up")
    message_id = answer["messageId"]

    looked = app.handle("message.send.key_lookup", {**session(ALPHA), "operationKey": operation})
    assert looked == {"status": "accepted", "commandId": operation,
                      "conversationId": answer["conversationId"], "messageId": message_id}

    def state() -> tuple[str, str]:
        status = app.handle("message.status", {**session(ALPHA), "messageId": message_id})
        [record] = status["records"]
        return status["state"], record["reason"]

    at_send = state()
    settle(booted)
    assert at_send == state() == ("fetched", "ACK_RECEIVED")


@pytest.mark.parametrize("legacy_agent", [False, True])
def test_targets_report_the_local_owner_without_registering_any_actor(golden_daemon, monkeypatch, legacy_agent):
    booted = boot(golden_daemon, monkeypatch, user_agent=legacy_agent)
    app = booted.app
    pin_owner(app, monkeypatch)
    registry = [agent.uri for agent in app.agents.list()]
    monkeypatch.setattr(app._local_delivery, "register_actor", lambda actor: pytest.fail(f"registered {actor}"))
    expected = [{"targetKind": "user", "targetUri": BOUND_TARGET, "actor": BOUND_TARGET,
                 "status": "local-inbox", "deliverable": True}]

    targets = app.handle("targets", {})["targets"]
    assert [row for row in targets if row["targetKind"] == "user"] == expected
    assert all("mobe-user" not in row["targetUri"] for row in targets)
    if legacy_agent:
        assert user_agent_id_address(app) not in {row["targetUri"] for row in targets}
    pin_owner(app, monkeypatch, "renamed")
    assert app.handle("targets", {"kind": "user"})["targets"] == expected
    assert [agent.uri for agent in app.agents.list()] == registry


@pytest.mark.parametrize("missing", ["binding", "issuer", "local-route"])
def test_advertised_user_when_a_stable_binding_cannot_receive(golden_daemon, monkeypatch, missing):
    app = boot_with_user_agent(golden_daemon, monkeypatch).app
    settings = pin_owner(app, monkeypatch)
    if missing == "binding":
        settings.unlink()
    with monkeypatch.context() as patch:
        if missing == "local-route":
            patch.setattr(app, "_local_delivery", None)
        elif missing == "issuer":
            patch.setattr(app, "user_issuer", "https://other.invalid")
        assert app.handle("targets", {"kind": "user"})["targets"] == []


def test_user_receipt_survives_conversation_storage_outage(owner_send) -> None:
    booted, _, _, _, submit = owner_send
    app = booted.app
    settle(booted)
    answer = submit("key-uc02-outage-operation-01")
    message_id = answer["messageId"]
    params = {**session(ALPHA), "operationKey": "key-uc02-outage-operation-01"}
    receipt = app.handle("message.send.key_lookup", params)
    assert receipt == {
        "status": "accepted",
        "commandId": params["operationKey"],
        "messageId": message_id,
        "conversationId": answer["conversationId"],
    }

    cells = app._require_orgfs_runtime().facade
    cells.down = True
    try:
        failed = booted.recorder.run_once()
        assert failed.failed or failed.unavailable
        assert cells.refused
        assert app.handle("message.send.key_lookup", params) == receipt
        assert set(stored(app, message_id)) == {"inbox", "sender_copies"}
    finally:
        cells.down = False

    assert settle(booted).sources(message_id) == ["inbox", "sender_copies"]
    assert app.handle("message.send.key_lookup", params) == receipt
