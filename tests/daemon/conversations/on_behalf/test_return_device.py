"""An answer the owner sends for an Agent is that Agent's answer, wherever the owner asked from (#2979).

``owner_returns`` is what the owner-device exchange reads to find answers for the device that asked; the exchange
itself is covered in ``tests/daemon/transport/owner/test_return.py``.
"""

from __future__ import annotations

import json
import time

import pytest

from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET as USER
from tests.support.golden.app import golden_daemon as golden_daemon

HOLDER = "d." + "a" * 32
ASKING = "d." + "b" * 32
OTHER_USER = "user:u.ou_" + "9" * 32


@pytest.fixture
def holder(golden_daemon):
    app = golden_daemon(bound_owner=True, id_form=True, node=HOLDER).app
    return app, app.agents.require("alpha").uri


def _ask(app, agent: str, *, sender: str = USER, device: str = ASKING) -> None:
    assert app._inbox.receive(InboxMessage(
        message_id="asked", conversation_id="dc.elsewhere", sender=sender, recipient=agent,
        payload=b'{"message":"ready?"}', intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        idempotency_key="asked", created_at_ms=time.time_ns() // 1_000_000, summary="ready?", origin_node=device,
    )).accepted


def _answer(app, agent: str) -> dict:
    return app.handle(
        "message.reply",
        {"from": USER, "onBehalfOf": agent, "messageId": "asked", "message": "ready", "summary": "ready"},
        _trusted_message_origin="ipc",
    )


def _for_device(app, device: str) -> list[str]:
    return [row[1] for row in app._inbox.owner_returns(user=USER, local=HOLDER, peer=device, after=0, since=0)]


@pytest.mark.parametrize("device", [ASKING, HOLDER])
def test_the_answer_is_the_agents_and_waits_for_the_device_that_asked(holder, device: str) -> None:
    app, agent = holder
    _ask(app, agent, device=device)
    answered = _answer(app, agent)
    assert (answered["replied"], answered["acknowledged"]) == (True, True)
    assert _answer(app, agent) == answered
    got, = app._inbox.pending_messages(USER)
    assert (got.message_id, got.sender, got.conversation_id) == (answered["replyMessageId"], agent, "dc.elsewhere")
    assert json.loads(got.payload)["origin"] == {"via": "operator", "onBehalfOf": agent}
    assert _for_device(app, device) == [got.message_id]
    assert _for_device(app, "d." + "c" * 32) == []


def test_the_owner_still_cannot_answer_another_users_direct_message_for_an_agent(holder) -> None:
    app, agent = holder
    _ask(app, agent, sender=OTHER_USER)
    with pytest.raises(DaemonRequestError) as refused:
        _answer(app, agent)
    assert refused.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
    assert not app._inbox.outbox_items() and app._inbox.pending_messages(agent)
