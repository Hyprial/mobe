"""Acknowledge only intact recorded rows addressed to the serving home’s bound UID.

Legacy addresses and other users’ rows are not claims on this inbox. A missing
binding delays the observer; it never registers a route or creates an Agent.
"""

from __future__ import annotations

from typing import Any

from mobe.core.domain.messaging.delivery.ports import SOURCE_INBOX, InteractionRow
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, is_user_id_segment, parse_user_uri

__all__ = ["UserRowConsumer"]


class UserRowConsumer:
    """Acknowledge a durable UID delivery after the recorder reads back its body."""

    def __init__(self, app: Any) -> None:
        self._app = app

    def awaiting(self) -> tuple[frozenset[str], bool]:
        uid = self._app._bound_inbox_uid()
        if uid is None:
            return frozenset(), False
        pending = self._app._inbox.pending_messages(canonical_user_uri(uid))
        return frozenset(message.message_id for message in pending), True

    def recorded(self, row: InteractionRow, *, intact: bool) -> bool:
        message = row.message
        subject = parse_user_uri(message.recipient)
        if row.source != SOURCE_INBOX or not intact or not subject or not is_user_id_segment(subject):
            return True
        uid = self._app._bound_inbox_uid()
        if uid is None:
            return False
        if subject != uid:
            return True
        try:
            result = self._app.handle(
                "message.ack",
                {"from": message.recipient, "messageId": message.message_id},
                _trusted_message_origin="daemon",
            )
        except DaemonRequestError as error:
            if error.code == ipc_errors.SENDER_NOT_AUTHENTICATED:
                return False
            raise
        acknowledged = isinstance(result, dict) and bool(result.get("acknowledged"))
        self._app._log(
            "info" if acknowledged else "warn",
            "conversations",
            "conversation.user_row_acknowledged",
            messageId=message.message_id,
            acknowledged=acknowledged,
        )
        if not acknowledged:
            raise RuntimeError(f"message.ack did not acknowledge {message.message_id}")
        return True
