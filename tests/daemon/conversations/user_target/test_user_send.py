"""Public ``message.send`` uses the serving account's bound UID inbox.

``DEFAULT_ALPHA_USER`` is the default conversation of ALPHA and the owner as
dev derives it today.  Each machine's user agent has its own registry-minted
id; ``FORMER_USER_AGENT_ID`` is the id an older build derived from the owner
for every machine.

Decision (2026-12-03, product rename): the derived ids in this file were
recorded again. The seed tags hold the product name and changed with it, by
owner ruling (the derivation seeds follow the rename as a breaking migration,
R2). Each new value had to agree between two sources: the renamed
derivation, and a standard-library reference that had first reproduced
every previous value from the source before the rename. The framing and
the formulas did not change. The record of the re-recording is in the
module docstring of ``tests/daemon/conversations/keys/test_frozen_keys.py``.
Only ``DEFAULT_ALPHA_USER`` changed.
"""

from __future__ import annotations

import pytest

from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import send, session
from tests.daemon.conversations.bypass.bypass_support import boot, settle, stored
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET,
    boot_with_user_agent,
    pin_owner,
    user_agent_id_address,
)
from tests.support.golden.app import ALPHA, OWNER_USER, golden_daemon as golden_daemon

DEFAULT_ALPHA_USER = "dc.274nyuw5e3t2r2mjhevbzyqpse"
FORMER_USER_AGENT_ID = "a.vataro664zkhlfnya2ubzymqxq"


def _default_send(app, key: str, *, to: str = BOUND_TARGET) -> dict:
    return app.handle(
        "message.send",
        {**session(ALPHA), "to": [to], "summary": f"summary {key}",
         "message": f"body {key}", "idempotencyKey": f"key-{key}"},
    )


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


def test_role_carrying_message_to_the_owner_is_refused(golden_daemon, monkeypatch) -> None:
    booted = boot_with_user_agent(golden_daemon, monkeypatch)
    params = {**session(ALPHA), "to": [BOUND_TARGET], "summary": "s", "message": "do it",
              "idempotencyKey": "key-role", "role": "execute"}

    with pytest.raises(DaemonRequestError) as refused:
        booted.app.handle("message.send", params)

    assert refused.value.code == ipc_errors.DISPATCH_ROLE_MISMATCH
    assert booted.daemon.user_delivery.requests == []


def test_without_a_local_user_agent_the_send_is_refused(golden_daemon, monkeypatch) -> None:
    """I7a: nothing is queued and there is no user agent cell to push through."""

    booted = boot(golden_daemon, monkeypatch)

    with pytest.raises(DaemonRequestError) as refused:
        send(booted.app, ALPHA, OWNER_USER, "nowhere")

    assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
    assert booted.daemon.user_delivery.requests == []


def test_another_owners_user_target_keeps_the_push_only_path(golden_daemon, monkeypatch) -> None:
    booted = boot(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    other_uid = "u.ou_" + "c" * 32

    answer = send(booted.app, ALPHA, "user:" + other_uid, "other-owner")

    [delivery] = answer["deliveries"]
    assert "pushed" not in delivery
    assert stored(booted.app, delivery["messageId"]) == {}
    [request] = booted.daemon.user_delivery.requests
    assert request.owner == other_uid


def test_key_lookup_and_status_answer_for_a_message_to_the_owner(golden_daemon, monkeypatch) -> None:
    """``message.status`` speaks of the queue only: this node's inbox received
    the row, the answer a local agent target gets.  Whether the owner push
    went out is the send result's ``pushed``."""

    booted = boot_with_user_agent(golden_daemon, monkeypatch)
    app = booted.app
    pin_owner(app, monkeypatch)
    operation = "lookup-operation-key-0001"
    answer = app.handle("message.send", {
        **session(ALPHA), "to": [BOUND_TARGET], "summary": "s", "message": "look me up",
        "idempotencyKey": operation,
    })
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
def test_targets_advertise_the_bound_uid_without_registering_any_actor(golden_daemon, monkeypatch, legacy_agent):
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
def test_targets_do_not_offer_an_unusable_or_legacy_user_address(golden_daemon, monkeypatch, missing):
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


def test_user_receipt_survives_conversation_storage_outage(golden_daemon, monkeypatch) -> None:
    booted = boot_with_user_agent(golden_daemon, monkeypatch)
    app = booted.app
    pin_owner(app, monkeypatch)
    settle(booted)
    answer = send(app, ALPHA, BOUND_TARGET, "uc02-outage-operation-01")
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
