"""An operator may inspect this home's recorded UID deliveries at their original endpoints."""

import json

import pytest

from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.bypass.bypass_support import boot, settle
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.support.golden.app import ADAPTER, ALPHA, OWNER_USER, golden_daemon as golden_daemon


def test_operator_can_inspect_bound_deliveries_and_separate_legacy_records(golden_daemon, monkeypatch):
    booted = boot(golden_daemon, monkeypatch)
    app = booted.app
    body = {"conversationId": "across-cutover", "message": "record", "summary": "record"}
    legacy = app.handle("message.send", {
        "from": OWNER_USER, "to": [ALPHA], "idempotencyKey": "legacy", **body,
    })
    settings = pin_owner(app, monkeypatch)
    sender = f"adapter:lark:{ADAPTER}"
    bound = app._send_local_user_message(BOUND_TARGET, {
        "from": sender, "idempotencyKey": "bound", **body,
    })
    settle(booted)

    def history(participant):
        page = app.handle("message.history", {"from": participant, "conversationId": body["conversationId"]},
                          _trusted_message_origin="ipc")
        return {row["messageId"]: (row["from"], row["to"]) for row in page["entries"]}

    def delivery_status(participant):
        return app.handle("message.status", {"from": participant, "messageId": bound["messageId"]},
                          _trusted_message_origin="ipc")

    receipt = delivery_status(BOUND_TARGET)
    assert receipt["state"] == "fetched"
    assert delivery_status(OWNER_USER)["records"] == receipt["records"]

    binding_rows = {bound["messageId"]: (sender, BOUND_TARGET)}
    old_rows = {legacy["messageId"]: (OWNER_USER, ALPHA)}
    assert history(BOUND_TARGET) == binding_rows
    assert history(OWNER_USER) == {**old_rows, **binding_rows}
    with pytest.raises(DaemonRequestError) as foreign:
        history("user:u.ou_" + "d" * 32)
    assert foreign.value.code == ipc_errors.SENDER_NOT_AUTHENTICATED
    data = json.loads(settings.read_text())
    del data["homeAccount"]
    settings.write_text(json.dumps(data))
    with pytest.raises(DaemonRequestError) as unbound:
        history(BOUND_TARGET)
    assert unbound.value.code == ipc_errors.SENDER_NOT_AUTHENTICATED
    assert history(OWNER_USER) == old_rows
    assert delivery_status(OWNER_USER)["state"] == "unknown"
