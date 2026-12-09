"""Verify public user delivery, its persisted peers, and refusal of route addresses."""

from __future__ import annotations

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.acceptance.acceptance_support import send, session
from tests.daemon.conversations.bypass.bypass_support import boot, settle, stored
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, boot_with_bound_owner
from tests.support.golden.app import (
    ADAPTER,
    ALPHA,
    golden_daemon as golden_daemon,
)

ROUTE = f"route:{ADAPTER}:group"


def _conversation_peers(app, actor_params) -> set[str]:
    listed = app.handle("conversations.list", actor_params)
    return {str(head["peer"]) for head in listed["conversations"]}


def test_send_to_user_target_is_queued_recorded_and_pushed(
    golden_daemon, monkeypatch
) -> None:
    recipient = BOUND_TARGET
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app

    answer = send(app, ALPHA, recipient, "to-user", text="note for the owner")

    [delivery] = answer["deliveries"]
    assert delivery["accepted"] is True
    assert delivery["queued"] is False
    assert (delivery["pushed"], delivery["pushCode"]) == (False, "TARGET_UNRESOLVED")
    assert booted.daemon.user_delivery.requests == []

    rows = stored(app, str(delivery["messageId"]))
    assert set(rows) == {"inbox", "sender_copies"}
    assert {row["recipient"] for row in rows.values()} == {recipient}
    settled = settle(booted)
    assert settled.recorded_messages() == {booted.control, delivery["messageId"]}
    assert recipient in _conversation_peers(app, session(ALPHA))
    assert ALPHA in _conversation_peers(app, {"from": recipient})


def test_a_route_target_is_refused_and_writes_nothing(golden_daemon, monkeypatch) -> None:
    """I4b: ``route:`` is no send address; nothing is posted, queued or recorded."""

    booted = boot(golden_daemon, monkeypatch)
    app = booted.app

    with pytest.raises(DaemonRequestError) as refused:
        send(app, ALPHA, ROUTE, "to-route", text="note for the group")

    assert refused.value.code == "UNSUPPORTED_TARGET"
    assert refused.value.data == {"target": ROUTE}
    assert booted.daemon.gateway.calls == []
    settled = settle(booted)
    assert settled.recorded_messages() == {booted.control}
    assert ROUTE not in _conversation_peers(app, session(ALPHA))
