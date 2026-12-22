"""Handler and producer tests for the edge.api message port (#1357, #1414).

These cover who produces each member, what each handler forwards, that
``conversations.post`` sends through the same member as ``message.send``, and
that the member-delivery retry's admission step passes the caller origin on.
The origin is a value no handler knows, so a hard-coded one fails.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.api.ports import MessagePort
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from tests.support.application_port import FakeMessagePort

_RENAMED = {
    "_ipc_message_send": "submit_message",
    "_ipc_message_send_lookup": "lookup_sent_message",
    "_ipc_message_send_key_lookup": "lookup_message_by_key",
    "_ipc_message_query": "query_messages",
    "_ipc_message_pending_list": "list_pending_messages",
    "_ipc_message_pending_batch": "batch_pending_messages",
    "_ipc_message_pending_wait": "wait_pending_messages",
    "_ipc_progress_list": "list_message_progress",
    "_ipc_message_status": "read_message_status",
    "_ipc_message_ack": "acknowledge_message",
    "_ipc_message_read_body": "read_message_body",
    "_ipc_message_settle_hint": "record_settle_hint",
    "_ipc_message_reply": "submit_message_reply",
    "_ipc_outbox_list": "list_outbox_entries",
    "_ipc_outbox_prune": "prune_outbox_entries",
    "_ipc_targets": "list_message_targets",
    "_admit_member_delivery_retry": "admit_member_delivery_retry",
    "_ipc_member_delivery_retry": "retry_delivery_to_member",
}


def test_the_port_members_replace_the_private_names() -> None:
    assert isinstance(FakeMessagePort(), MessagePort)
    for old, new in _RENAMED.items():
        assert callable(getattr(DaemonApplication, new))
        assert not hasattr(DaemonApplication, old)


_ORIGIN = {"_trusted_message_origin": "port-test-origin"}


@pytest.mark.parametrize(
    ("method", "member", "args", "kwargs"),
    [
        ("message.send", "submit_message", ("message.send", {"x": 1}), _ORIGIN),
        ("conversations.post", "submit_message", ("message.send", {"x": 1}), _ORIGIN),
        ("message.send.lookup", "lookup_sent_message", ("message.send.lookup", {"x": 1}), _ORIGIN),
        ("message.send.key_lookup", "lookup_message_by_key", ("message.send.key_lookup", {"x": 1}), _ORIGIN),
        ("message.pending.list", "list_pending_messages", ("message.pending.list", {"x": 1}), _ORIGIN),
        ("message.pending.batch", "batch_pending_messages", ("message.pending.batch", {"x": 1}), _ORIGIN),
        ("message.pending.wait", "wait_pending_messages", ("message.pending.wait", {"x": 1}), _ORIGIN),
        ("message.read_body", "read_message_body", ("message.read_body", {"x": 1}), _ORIGIN),
        ("message.settle_hint", "record_settle_hint", ("message.settle_hint", {"x": 1}), _ORIGIN),
        ("message.ack", "acknowledge_message", ("message.ack", {"x": 1}), _ORIGIN),
        ("message.reply", "submit_message_reply", ("message.reply", {"x": 1}), _ORIGIN),
        ("message.query", "query_messages", ({"x": 1},), _ORIGIN),
        ("message.status", "read_message_status", ({"x": 1},), _ORIGIN),
        ("progress.list", "list_message_progress", ("progress.list", {"x": 1}), _ORIGIN),
        ("outbox.list", "list_outbox_entries", (), {}),
        ("outbox.prune", "prune_outbox_entries", ({"x": 1},), {}),
        ("targets", "list_message_targets", ({"x": 1},), {}),
        ("message.member_delivery.retry", "retry_delivery_to_member", ({"x": 1},), {}),
    ],
)
def test_the_handler_only_calls_its_port_member(method, member, args, kwargs) -> None:
    calls: list[tuple[Any, ...]] = []
    result = {"ok": True}

    def record(self, *a, **k):
        calls.append((a, k))
        return result

    port = type("Port", (FakeMessagePort,), {member: record})()
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    assert binding.handler(port, {"x": 1}, trusted_message_origin="port-test-origin") == result
    assert calls == [(args, kwargs)]


def test_the_member_retry_is_admitted_with_the_caller_origin() -> None:
    calls: list[tuple[Any, ...]] = []

    class Port(FakeMessagePort):
        def admit_member_delivery_retry(self, params, origin):
            calls.append((params, origin))

    binding = METHOD_REGISTRY.get("message.member_delivery.retry")
    assert binding is not None and binding.preauthorize is not None
    binding.preauthorize(Port(), {"x": 1}, trusted_message_origin="port-test-origin")
    assert calls == [({"x": 1}, "port-test-origin")]
