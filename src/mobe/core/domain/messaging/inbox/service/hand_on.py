"""Close one inbox row and store its successor in a single transaction.

The one caller is the explicit handoff between cell members.  Sends, receives
and acknowledgements do not come through here.

- The parts are the ones ``receive`` and ``ack`` run: this module adds no second
  spelling of a write.
- Every refusal is raised inside the transaction, so it undoes whatever came
  before it.  A refusal and an error both leave the file as it was.
- The source is closed before the successor is stored.  The shared size limit
  then counts the inbox without the row that is leaving.
- The recipient's claim is read inside this entry, under the inbox's own lock,
  and before the transaction starts, which is the rule ``receive`` follows: the
  claim reads other stores and must not run while the file is locked for writing.
  An unclaimed recipient is only refused.  ``receive`` would also record a failed
  delivery and tell the sender, whose message is still held here.
- Any trace under the successor's id or key refuses: a row in either direction, a
  dead letter, a deduplication record, a delivery record or a failure record.  A
  trace means the id was used before, and nothing here can tell by whom.  An
  expired deduplication record counts as gone, as it does in ``receive``.
- Codes are those of the calls this replaces: ``MESSAGE_ACK_UNAVAILABLE`` when the
  source cannot be closed, ``TARGET_UNRESOLVED`` for the claim, the size limit's
  own code, and ``duplicate`` without acknowledgement when the id was used before.
"""

from __future__ import annotations

from mobe.core.domain.messaging.inbox.contracts.api import InboxMessage, ReceiveResult
from mobe.core.domain.messaging.inbox.envelope.payload import adopt_payload_envelope
from mobe.core.domain.messaging.inbox.service.synchronization import _synchronized
from mobe.kernel import ipc_errors

_KEYED_TABLES = ("inbox", "outbox", "custody", "sender_copies", "delivery_status")
_ID_TABLES = ("dlq", "harness_failure_settlements", "harness_failure_attempts")


class _Refused(Exception):
    def __init__(self, result: ReceiveResult) -> None:
        super().__init__(result.code)
        self.result = result


class InboxServiceHandOnMixin:
    @_synchronized
    def hand_on(self, source: InboxMessage, successor: InboxMessage) -> ReceiveResult:
        """Settle ``source`` and store ``successor``, or change nothing."""

        now = self._now_ms()
        successor = adopt_payload_envelope(successor)
        claimed = self._recipient_claim(successor)
        try:
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                self._hand_on_locked(source, successor, claimed is True, now)
        except _Refused as refused:
            return refused.result
        return self._received(successor)

    def _hand_on_locked(
        self, source: InboxMessage, successor: InboxMessage, claimed: bool, now: int
    ) -> None:
        def refused(code: str | None, *, duplicate: bool = False) -> _Refused:
            return _Refused(
                ReceiveResult(
                    successor.message_id,
                    accepted=False,
                    acknowledged=False,
                    duplicate=duplicate,
                    code=code,
                )
            )

        row = self._open_row_locked(source.recipient, source.message_id)
        if (
            row is None
            or (row["expires_at_ms"] is not None and row["expires_at_ms"] <= now)
            or self._row_message(row) != source
        ):
            raise refused(ipc_errors.MESSAGE_ACK_UNAVAILABLE)
        if not claimed:
            raise refused(ipc_errors.TARGET_UNRESOLVED)
        keys, duplicate = self._live_dedup_locked(successor, now)
        if duplicate is not None or self._was_used_locked(successor):
            raise refused(None, duplicate=True)
        if not self._consume_row_locked(source.recipient, source.message_id, now):
            raise refused(ipc_errors.MESSAGE_ACK_UNAVAILABLE)
        self._retire_outbox_receipt_locked(source.sender, source.message_id, now)
        full = self._insert_received_locked(successor, keys, now)
        if full is not None:
            raise _Refused(full)

    def _was_used_locked(self, message: InboxMessage) -> bool:
        message_id, key = message.message_id, message.idempotency_key
        return any(
            self._db.execute(
                f"SELECT 1 FROM {table} WHERE message_id = ? OR idempotency_key = ? LIMIT 1",  # noqa: S608
                (message_id, key),
            ).fetchone()
            for table in _KEYED_TABLES
        ) or any(
            self._db.execute(
                f"SELECT 1 FROM {table} WHERE message_id = ? LIMIT 1",  # noqa: S608
                (message_id,),
            ).fetchone()
            for table in _ID_TABLES
        )


__all__ = ["InboxServiceHandOnMixin"]
