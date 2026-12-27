"""Handler and producer tests for the edge.api conversations port (#1357).

These cover who produces each member, what each conversations handler forwards,
that ``conversations.unread.list`` and ``conversations.read.mark`` reject direct
ids as declared-only without calling the port, and that every handler forwards a
distinct caller origin verbatim so a hard-coded origin fails.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.api.ports import ConversationsPort
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.application_port import FakeConversationsPort, stub_conversations_port

_RENAMED = {
    "_ipc_conversations_list": "list_conversations",
    "_ipc_conversations_history": "read_conversation_history",
    "_ipc_conversations_create": "create_conversation",
    "_ipc_conversations_get": "get_conversation",
    "_ipc_conversations_members_add": "add_conversation_member",
    "_ipc_conversations_members_remove": "remove_conversation_member",
    "_ipc_group_request": "dispatch_group_request",
    "_ipc_group_admission": "handle_group_admission",
    "_ipc_conversations_block_edit": "edit_conversation_block",
    "_ipc_conversations_members_publish_set": "set_conversation_member_publish",
}

_ORIGIN_VALUE = "port-conversations-distinct-origin"
_TRUSTED_MESSAGE_ORIGIN = {"_trusted_message_origin": _ORIGIN_VALUE}
_TRUSTED_ORIGIN = {"trusted_origin": _ORIGIN_VALUE}
_GROUP_ID = "g." + "a" * 26
_DIRECT_ID = "c." + "a" * 26


def test_the_port_members_replace_the_private_names() -> None:
    assert isinstance(FakeConversationsPort(), ConversationsPort)
    for old, new in _RENAMED.items():
        assert callable(getattr(DaemonApplication, new))
        assert not hasattr(DaemonApplication, old)


def test_stub_conversations_port_rejects_unknown_members() -> None:
    with pytest.raises(AttributeError):
        stub_conversations_port(not_a_port_member=lambda *_a, **_k: None)


@pytest.mark.parametrize(
    ("method", "params", "member", "args", "kwargs"),
    [
        (
            "conversations.list",
            {"x": 1},
            "list_conversations",
            ("conversations.list", {"x": 1}),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.history",
            {"x": 1},
            "read_conversation_history",
            ("conversations.history", {"x": 1}),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.create",
            {"x": 1},
            "create_conversation",
            ({"x": 1},),
            _TRUSTED_ORIGIN,
        ),
        (
            "conversations.get",
            {"x": 1},
            "get_conversation",
            ({"x": 1},),
            _TRUSTED_ORIGIN,
        ),
        (
            "conversations.members.add",
            {"x": 1},
            "add_conversation_member",
            ({"x": 1},),
            _TRUSTED_ORIGIN,
        ),
        (
            "conversations.members.remove",
            {"x": 1},
            "remove_conversation_member",
            ({"x": 1},),
            _TRUSTED_ORIGIN,
        ),
        (
            "conversations.members.leave",
            {"x": 1},
            "dispatch_group_request",
            ("conversations.members.leave", {"x": 1}),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.members.leave.cancel",
            {"x": 1},
            "dispatch_group_request",
            ("conversations.members.leave.cancel", {"x": 1}),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.members.leave.status",
            {"x": 1},
            "dispatch_group_request",
            ("conversations.members.leave.status", {"x": 1}),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.group.create",
            {"x": 1},
            "dispatch_group_request",
            ("conversations.group.create", {"x": 1}),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.group.list",
            {"x": 1},
            "dispatch_group_request",
            ("conversations.group.list", {"x": 1}),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.admission",
            {"x": 1},
            "handle_group_admission",
            ({"x": 1}, _ORIGIN_VALUE),
            {},
        ),
        (
            "conversations.block.edit",
            {"x": 1},
            "edit_conversation_block",
            ({"x": 1},),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.members.publish.set",
            {"x": 1},
            "set_conversation_member_publish",
            ({"x": 1},),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.unread.list",
            {"conversationIds": [_GROUP_ID]},
            "dispatch_group_request",
            ("conversations.unread.list", {"conversationIds": [_GROUP_ID]}),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.unread.list",
            {},
            "dispatch_group_request",
            ("conversations.unread.list", {}),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
        (
            "conversations.read.mark",
            {"conversationId": _GROUP_ID},
            "dispatch_group_request",
            ("conversations.read.mark", {"conversationId": _GROUP_ID}),
            _TRUSTED_MESSAGE_ORIGIN,
        ),
    ],
)
def test_the_handler_only_calls_its_port_member(method, params, member, args, kwargs) -> None:
    calls: list[tuple[Any, ...]] = []
    result = {"ok": True}

    def record(*a, **k):
        calls.append((a, k))
        return result

    port = stub_conversations_port(**{member: record})
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    assert binding.handler(port, params, trusted_message_origin=_ORIGIN_VALUE) == result
    assert calls == [(args, kwargs)]


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("conversations.unread.list", {"conversationIds": [_DIRECT_ID]}),
        ("conversations.unread.list", {"conversationIds": [_GROUP_ID, _DIRECT_ID]}),
        ("conversations.read.mark", {"conversationId": _DIRECT_ID}),
    ],
)
def test_surface_handlers_refuse_direct_ids_without_calling_port(method, params) -> None:
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    with pytest.raises(DaemonRequestError) as raised:
        binding.handler(FakeConversationsPort(), params, trusted_message_origin=_ORIGIN_VALUE)
    assert raised.value.code == ipc_errors.METHOD_NOT_FOUND
    assert raised.value.data["reason"] == "DECLARED_ONLY"
