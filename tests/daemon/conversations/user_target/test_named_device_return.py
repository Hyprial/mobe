"""Reproduce named-node agent replies without weakening either endpoint's identity checks."""

from dataclasses import replace
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle, InboxMessage, InboxService, MemoryDeliveryTransport, ZenohInboxEndpoint,
)
from mobe.core.domain.messaging.inbox.links.zenoh_link import encode_delivery_frame
from mobe.kernel import DaemonRequestError, canonical_agent_uri, ipc_errors, reply_message_id
from tests.daemon.conversations.user_target.test_user_reply import REMOTE_DEVICE, REMOTE_USER, _reply
from tests.daemon.conversations.user_target.user_target_support import boot_with_bound_owner
from tests.daemon.transport.inbox.test_user_return import ASKER, HERE, UID, answer, question
from tests.daemon.transport.inbox.test_zenoh_inbox_integration import _RecordingSession
from tests.support.golden.app import ALPHA, golden_daemon as golden_daemon


@pytest.mark.parametrize("node", ["named-requester", None, REMOTE_DEVICE])
def test_request_origin_is_not_a_verified_return_route(golden_daemon, monkeypatch, node):
    boot = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app, network = boot.app, boot.daemon.transport
    if node:
        network.set_online(node, True)
    msg = InboxMessage(
        message_id="request-one", conversation_id="direct", sender=REMOTE_USER, recipient=ALPHA,
        payload=b'{"message":"join"}', intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=time.time_ns() // 1_000_000, origin_node=node,
    )
    app._inbox.receive(msg)
    reply = reply_message_id(msg.message_id)
    network.confirm_direct(reply)
    result = _reply(app, msg.message_id)
    assert result["acknowledged"]
    if node == REMOTE_DEVICE:
        assert not result["queued"] and network.delivered.count(reply) == 1
        return
    assert result["queued"]
    held, = app._inbox.outbox_items()
    assert held.message.message_id == reply
    assert held.message.reply_device is None
    assert held.message.delivery_target == REMOTE_USER
    assert not held.message.direct_user
    assert reply not in network.delivered


def test_reverse_match_does_not_upgrade_a_named_agent(tmp_path):
    named = canonical_agent_uri("remote", "named-agent-node", "helper")
    service = InboxService(tmp_path / "in.db", MemoryDeliveryTransport(), node_id=HERE)
    endpoint = ZenohInboxEndpoint(_RecordingSession(), service, HERE, bound_uid=lambda: UID)
    try:
        service.submit(replace(question(), recipient=named), defer_direct=True)
        msg = replace(answer(), sender=named, origin_node="named-agent-node")
        endpoint._on_inbox(SimpleNamespace(payload=encode_delivery_frame(msg)))
        assert not service.pending_messages(ASKER)
        assert not service.has_received(msg.message_id)
    finally:
        endpoint.close()
        service.close()


def test_matching_current_device_and_uid_do_not_supply_missing_original_pin(monkeypatch):
    route = SimpleNamespace(peer={"deviceId": "named-requester", "uid": UID}, seat_pin="p" * 64, message_pins=("p" * 64, "q" * 64))
    monkeypatch.setattr(peer, "routes_for", lambda app: [route])
    original = replace(question(), origin_node=route.peer["deviceId"])
    assert not original.direct_user
    with pytest.raises(DaemonRequestError) as caught:
        peer.reply_pin(object(), original)
    assert caught.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
