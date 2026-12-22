"""Consumer-owned application port for conversations-domain operations.

Opened in #1357: the ``conversations.*`` handlers (except ``conversations.post``,
which uses ``MessagePort.submit_message``) call these members instead of private
``DaemonApplication`` producers.  The names differ from the handler functions
and every existing symbol in ``src`` and ``tests`` because the network
reachability gate resolves calls by short name.  ``trusted_origin`` and
``_trusted_message_origin`` keep the producers' keyword signatures.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ConversationsPort(Protocol):
    """Typed application surface consumed by conversations-domain edge handlers."""

    def list_conversations(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def read_conversation_history(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def create_conversation(
        self, params: dict[str, Any], *, trusted_origin: str | None = None
    ) -> Any: ...

    def get_conversation(
        self, params: dict[str, Any], *, trusted_origin: str | None = None
    ) -> Any: ...

    def add_conversation_member(
        self, params: dict[str, Any], *, trusted_origin: str | None = None
    ) -> Any: ...

    def remove_conversation_member(
        self, params: dict[str, Any], *, trusted_origin: str | None = None
    ) -> Any: ...

    def dispatch_group_request(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def handle_group_admission(
        self, params: dict[str, Any], trusted_origin: str | None
    ) -> Any: ...

    def handle_reception(
        self, params: dict[str, Any], trusted_origin: str | None
    ) -> Any: ...

    def edit_conversation_block(
        self, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def set_conversation_member_publish(
        self, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...


__all__ = ["ConversationsPort"]
