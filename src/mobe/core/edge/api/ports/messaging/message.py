"""Consumer-owned application port for message-domain operations.

Opened in #1357 slice 8 (#1414): the ``message.*``, ``outbox.*``,
``progress.list`` and ``targets`` handlers call these members instead of
private ``DaemonApplication`` producers; ``conversations.post`` sends through
the same ``submit_message``.  The names differ from the handler functions
because the network reachability gate resolves calls by short name.
``_trusted_message_origin`` keeps the producers' keyword.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class MessagePort(Protocol):
    """Typed application surface consumed by message-domain edge handlers."""

    def submit_message(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def lookup_sent_message(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def lookup_message_by_key(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def list_pending_messages(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def batch_pending_messages(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def wait_pending_messages(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def list_message_progress(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def acknowledge_message(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def read_message_body(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def record_settle_hint(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def submit_message_reply(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None
    ) -> Any: ...

    def query_messages(self, params: dict[str, Any], *, _trusted_message_origin: str | None = None) -> Any: ...

    def read_message_status(self, params: dict[str, Any], _trusted_message_origin: str | None = None) -> Any: ...

    def list_outbox_entries(self) -> Any: ...

    def prune_outbox_entries(self, params: dict[str, Any]) -> Any: ...

    def list_message_targets(self, params: dict[str, Any]) -> Any: ...

    def admit_member_delivery_retry(self, params: Any, origin: str | None) -> None: ...

    def retry_delivery_to_member(self, params: Any) -> Any: ...


__all__ = ["MessagePort"]
