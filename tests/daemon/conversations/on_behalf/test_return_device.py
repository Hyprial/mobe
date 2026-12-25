"""An answer the owner sends for an Agent goes back to the computer the owner asked from (#2979).

Two computers of one user: the daemon under test holds the Agent, the other one is an inbox with the endpoint a
daemon binds for its own device.  The answer crosses as the frame the link would send, so the asking side applies
its real admission rule: only the Agent that was asked, on its own device, may answer.
"""

from __future__ import annotations

import json
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle, InboxMessage, InboxService, MemoryDeliveryTransport, ZenohInboxEndpoint,
)
from mobe.core.domain.messaging.inbox.links.zenoh_link import encode_delivery_frame
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET as USER
from tests.daemon.transport.inbox.test_zenoh_inbox_integration import _RecordingSession
from tests.support.golden.app import OWNER_UID, golden_daemon as golden_daemon

HOLDER = "d." + "a" * 32
ASKING = "d." + "b" * 32
OTHER_USER = "user:u.ou_" + "9" * 32


@pytest.fixture
def holder(golden_daemon):
    daemon = golden_daemon(bound_owner=True, id_form=True, node=HOLDER)
    return daemon, daemon.app.agents.require("alpha").uri


def _question(agent: str, sender: str = USER) -> InboxMessage:
    return InboxMessage(
        message_id="asked-elsewhere", conversation_id="dc.elsewhere", sender=sender, recipient=agent,
        payload=b'{"message":"ready?"}', intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        idempotency_key="asked", created_at_ms=time.time_ns() // 1_000_000, summary="ready?",
    )


def _answer(app, agent: str, text: str = "ready") -> dict:
    return app.handle(
        "message.reply",
        {"from": USER, "onBehalfOf": agent, "messageId": "asked-elsewhere", "message": text, "summary": text},
        _trusted_message_origin="ipc",
    )


@pytest.mark.parametrize("online", [True, False])
def test_the_answer_reaches_the_computer_the_owner_asked_from(holder, tmp_path, online: bool) -> None:
    daemon, agent = holder
    app, network = daemon.app, daemon.transport
    network.set_online(ASKING, False)
    asking = InboxService(tmp_path / "asking.db", MemoryDeliveryTransport(), node_id=ASKING)
    endpoint = ZenohInboxEndpoint(_RecordingSession(), asking, ASKING, bound_uid=lambda: "u." + OWNER_UID)
    try:
        asking.submit(_question(agent), defer_direct=True)
        assert app._inbox.receive(replace(_question(agent), origin_node=ASKING)).accepted
        answered = _answer(app, agent)
        assert answered["acknowledged"] is True and answered["queued"] is True
        held, = app._inbox.outbox_items()
        assert held.message.delivery_target == ASKING
        assert json.loads(held.message.payload)["origin"] == {"via": "operator", "onBehalfOf": agent}
        assert _answer(app, agent) == answered
        frame = encode_delivery_frame(replace(held.message, origin_node=HOLDER))
        endpoint._on_inbox(SimpleNamespace(payload=frame))
        got, = asking.pending_messages(USER)
        assert (got.message_id, got.sender, got.conversation_id) == (answered["replyMessageId"], agent, "dc.elsewhere")
        if online:
            network.confirm_direct(got.message_id)
            network.set_online(ASKING, True)
            app._inbox.retry_due(now_ms=held.next_attempt_ms + 1)
            assert network.delivered.count(got.message_id) == 1 and not app._inbox.outbox_items()
    finally:
        endpoint.close()
        asking.close()


def test_a_question_asked_here_is_answered_here(holder) -> None:
    daemon, agent = holder
    app = daemon.app
    assert app._inbox.receive(replace(_question(agent), origin_node=HOLDER)).accepted
    answered = _answer(app, agent)
    assert answered["replied"] is True and not app._inbox.outbox_items()
    got, = app._inbox.pending_messages(USER)
    assert (got.message_id, got.sender) == (answered["replyMessageId"], agent)


def test_the_owner_still_cannot_answer_another_users_direct_message_for_an_agent(holder) -> None:
    daemon, agent = holder
    app = daemon.app
    assert app._inbox.receive(replace(_question(agent, OTHER_USER), origin_node=ASKING)).accepted
    with pytest.raises(DaemonRequestError) as refused:
        _answer(app, agent)
    assert refused.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
    assert not app._inbox.outbox_items() and app._inbox.pending_messages(agent)
