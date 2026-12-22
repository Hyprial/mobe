"""Typed fake base class for edge.api ConversationsPort tests."""

from __future__ import annotations

from typing import Any


class FakeConversationsPort:
    """Typed test double base implementing ConversationsPort with NotImplementedError defaults."""

    def list_conversations(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("list_conversations")

    def read_conversation_history(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("read_conversation_history")

    def create_conversation(
        self, params: Any, *, trusted_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("create_conversation")

    def get_conversation(
        self, params: Any, *, trusted_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("get_conversation")

    def add_conversation_member(
        self, params: Any, *, trusted_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("add_conversation_member")

    def remove_conversation_member(
        self, params: Any, *, trusted_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("remove_conversation_member")

    def dispatch_group_request(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("dispatch_group_request")

    def handle_group_admission(
        self, params: Any, trusted_origin: str | None
    ) -> Any:
        raise NotImplementedError("handle_group_admission")

    def handle_reception(self, params: Any, trusted_origin: str | None) -> Any:
        raise NotImplementedError("handle_reception")

    def edit_conversation_block(
        self, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("edit_conversation_block")

    def set_conversation_member_publish(
        self, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("set_conversation_member_publish")


def stub_conversations_port(**members: Any) -> FakeConversationsPort:
    """Return a fake port with the given members replaced; unknown names fail."""
    port = FakeConversationsPort()
    for name, value in members.items():
        if not hasattr(FakeConversationsPort, name):
            raise AttributeError(f"ConversationsPort has no member {name!r}")
        setattr(port, name, value)
    return port


__all__ = ["FakeConversationsPort", "stub_conversations_port"]
