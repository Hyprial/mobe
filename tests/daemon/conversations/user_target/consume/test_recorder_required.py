"""A bound UID message stays in its inbox while the conversation recorder is offline."""

import pytest

from tests.daemon.acceptance.acceptance_support import session
from tests.daemon.conversations.bypass.bypass_support import stored
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET, boot_with_bound_owner, bound_sender as bound_sender,
)
from tests.support.golden.app import ADAPTER, ALPHA, golden_daemon as golden_daemon
from tests.support.identity.cell_push import bind_user_agent


@pytest.mark.parametrize("recorder", ["absent", "closed"])
def test_bound_uid_keeps_the_original_message_until_a_recorder_can_ack_it(
    golden_daemon, monkeypatch, bound_sender, recorder,
):
    if recorder == "closed":
        booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
        daemon = booted.daemon
        daemon.app._conversation_recorder_closed = True
    else:
        daemon = golden_daemon(bound_owner=True, user_agent=True)
        assert getattr(daemon.app, "_conversation_recorder", None) is None
    app = daemon.app
    bind_user_agent(app, ADAPTER)
    params = {**session(ALPHA), "summary": "recorder offline", "message": "keep this message",
              "idempotencyKey": "recorder-offline"}
    first = bound_sender(app, params)
    delivery, = first["deliveries"]
    assert delivery["accepted"] and delivery["target"] == BOUND_TARGET
    assert not delivery["pushed"]
    assert bound_sender(app, params)["deliveries"] == [delivery]
    assert [row.message_id for row in app._inbox.pending_messages(BOUND_TARGET)] == [first["messageId"]]
    assert set(stored(app, first["messageId"])) == {"inbox", "sender_copies"}
    assert not daemon.gateway.calls and not daemon.user_delivery.requests
