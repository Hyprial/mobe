"""Typed fake base class for edge.api MessagePort tests."""

from __future__ import annotations

from typing import Any


class FakeMessagePort:
    """Typed test double base implementing MessagePort with NotImplementedError defaults."""

    def submit_message(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("submit_message")

    def lookup_sent_message(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("lookup_sent_message")

    def lookup_message_by_key(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("lookup_message_by_key")

    def list_pending_messages(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("list_pending_messages")

    def batch_pending_messages(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("batch_pending_messages")

    def wait_pending_messages(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("wait_pending_messages")

    def list_message_progress(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("list_message_progress")

    def acknowledge_message(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("acknowledge_message")

    def read_message_body(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("read_message_body")

    def record_settle_hint(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("record_settle_hint")

    def submit_message_reply(
        self, method: str, params: Any, _trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("submit_message_reply")

    def query_messages(self, params: Any, *, _trusted_message_origin: str | None = None) -> Any:
        raise NotImplementedError("query_messages")

    def read_message_status(self, params: Any, _trusted_message_origin: str | None = None) -> Any:
        raise NotImplementedError("read_message_status")

    def list_outbox_entries(self) -> Any:
        raise NotImplementedError("list_outbox_entries")

    def prune_outbox_entries(self, params: Any) -> Any:
        raise NotImplementedError("prune_outbox_entries")

    def list_message_targets(self, params: Any) -> Any:
        raise NotImplementedError("list_message_targets")

    def admit_member_delivery_retry(self, params: Any, origin: str | None) -> None:
        raise NotImplementedError("admit_member_delivery_retry")

    def retry_delivery_to_member(self, params: Any) -> Any:
        raise NotImplementedError("retry_delivery_to_member")


def stub_message_port(**members: Any) -> FakeMessagePort:
    """Return a fake port with the given members replaced; unknown names fail."""
    port = FakeMessagePort()
    for name, value in members.items():
        if not hasattr(FakeMessagePort, name):
            raise AttributeError(f"MessagePort has no member {name!r}")
        setattr(port, name, value)
    return port


__all__ = ["FakeMessagePort", "stub_message_port"]
