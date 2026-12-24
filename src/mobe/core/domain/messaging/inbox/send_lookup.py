"""Read acceptance evidence without submitting, fetching or acknowledging mail.

``compare_send`` answers whether a repeated operation key carries other
content than the send it already names, and which conversation holds that send:

- It compares only what a caller writes: text, summary, topic, reply target,
  block kind and tags, and the conversation.  The origin and the creation time
  are the daemon's and never count.
- A call that names no conversation means the default one of its two ends.
  That id is a pure function of the two addresses, and every build whose
  message ids match today's derived it the same way, so a copy stored anywhere
  else was sent to a named conversation and is a conflict.  The default is
  taken from the stored ends: a sender address that changed since the first
  attempt is not other content.
- Only a proven difference is a conflict.  Known limits, where the first
  result is still answered:
  - the sender copy is deleted: nothing is compared;
  - the body is released: only text, reply target and conversation are
    compared, so a change of only topic, summary, kind or tags is not seen;
  - an older version left a field out (``replyTo`` in the body, the summary in
    the receipt digest): that field is not compared.
- A sender copy has no summary column.  The submission receipt's digest covers
  the whole command, so the stored copy is digested again with the summary of
  this call.  A receipt that matches the copy without any summary was written
  before summaries were digested, and leaves the summary unknown.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace

from mobe.core.domain.messaging.delivery import INVALID_TEXT_DIGEST, digest_text, text_sha256
from mobe.kernel import parse_agent_uri, parse_user_uri

_EMPTY_TEXT_DIGEST = digest_text("")
_BLOCK_KEYS = ("kind", "tags")


def _stored_text_digest(payload: object, dropped_at_ms: object, text_digest: object) -> str | None:
    """The text digest of one sender copy, whether or not its body was released.

    A retained body is classified now through ``classify_send_body``; a released
    body answers from the ``body_text_sha256`` written at release time.  ``None``
    marks an invalid record.
    """

    if dropped_at_ms is None:
        text_digest = text_sha256(payload)
    if not isinstance(text_digest, str) or text_digest == INVALID_TEXT_DIGEST:
        return None
    return text_digest


def compare_send(
    connection: sqlite3.Connection,
    *,
    message_id: str,
    text: str,
    summary: str,
    conversation_id: str | None,
    reply_to: str | None,
    topic: object,
    block: dict[str, object],
) -> tuple[bool, str | None]:
    """Whether *message_id* provably holds other content, and its conversation.

    The conversation is None when no sender copy is left.
    """

    from mobe.core.domain.messaging.conversations.ids import default_conversation_id, endpoint_key

    row = connection.execute(
        "SELECT * FROM sender_copies WHERE message_id = ?", (message_id,)
    ).fetchone()
    if row is None:
        return False, None
    stored_in = str(row["conversation_id"])
    meant = conversation_id or default_conversation_id(
        endpoint_key(row["sender"]), endpoint_key(row["recipient"])
    )
    differs = stored_in != meant or _body_differs(
        row, text=text, reply_to=reply_to, topic=topic, block=block
    ) or _summary_differs(connection, row, summary)
    return differs, stored_in


def _body_differs(
    row: sqlite3.Row, *, text: str, reply_to: str | None, topic: object, block: dict[str, object],
) -> bool:
    dropped = row["body_dropped_at_ms"] is not None
    text_digest = _stored_text_digest(
        row["payload"], row["body_dropped_at_ms"], row["body_text_sha256"]
    )
    if text_digest is None and not dropped:
        return False
    if text_digest is not None and text_digest != digest_text(text):
        return True
    body = json.loads(row["payload"])
    if (row["intent"] != "reply" or "replyTo" in body) and body.get("replyTo") != reply_to:
        return True
    if dropped:
        return False
    if "topic" in body and body["topic"] != topic:
        return True
    return {key: body[key] for key in _BLOCK_KEYS if key in body} != block


def _summary_differs(connection: sqlite3.Connection, row: sqlite3.Row, summary: str) -> bool:
    from mobe.core.domain.messaging.inbox.actor.custody.submit import DeliveryCustodySubmitMixin
    from mobe.core.domain.messaging.inbox.envelope import stored_message

    if row["body_dropped_at_ms"] is not None:
        return False
    digests = {
        str(receipt["command_digest"]) for receipt in connection.execute(
            "SELECT command_digest FROM actor_submission_receipts WHERE message_id = ?",
            (row["message_id"],),
        )
    }
    stored = stored_message(row)
    return bool(digests) and digests.isdisjoint(
        DeliveryCustodySubmitMixin._submission_command_digest(replace(stored, summary=value))
        for value in (summary, None)
    )


def lookup_send(
    connection: sqlite3.Connection,
    *,
    sender: str,
    conversation_id: str,
    target: str,
    text: str,
    idempotency_key: str,
) -> dict[str, str]:
    """Resolve a single-agent message.send from its retained sender copy.

    The stored key belongs to target index zero in the existing send contract.
    No message id is guessed. A copy commits atomically with its outbox entry,
    before delivery I/O, and survives deletion of that outbox entry. Absence
    never proves refusal: the original request may still be in flight.
    The text is compared by digest through the one ``classify_send_body``,
    so a sender copy whose body was released answers exactly as before.
    """
    rows = connection.execute(
        """SELECT message_id, payload, body_dropped_at_ms, body_text_sha256
             FROM sender_copies
             WHERE sender = ? AND conversation_id = ? AND recipient = ?
               AND idempotency_key = ? AND intent = 'request'
               AND lifecycle = 'durable_service'
             LIMIT 2""",
        (sender, conversation_id, target, f"{idempotency_key}:{target}:0"),
    ).fetchall()
    if not rows:
        return {"status": "unknown", "reason": "not-found"}
    if len(rows) != 1:
        return {"status": "unknown", "reason": "invalid-record"}
    message_id, payload, dropped_at_ms, stored_digest = rows[0]
    if not isinstance(message_id, str) or not message_id:
        return {"status": "unknown", "reason": "invalid-record"}
    text_digest = _stored_text_digest(payload, dropped_at_ms, stored_digest)
    if text_digest is None:
        return {"status": "unknown", "reason": "invalid-record"}
    if text_digest != digest_text(text):
        return {"status": "unknown", "reason": "request-mismatch"}
    return {
        "status": "accepted", "commandId": idempotency_key,
        "conversationId": conversation_id, "messageId": message_id,
    }


def key_lookup_send(
    connection: sqlite3.Connection, *, sender: str, operation_key: str,
) -> dict[str, str]:
    """Resolve a single-agent send from its operation key alone.

    Like ``lookup_send``, the body check goes through the text digest so a
    sender copy whose body was released (cell-model body retention) still
    answers ``accepted``; an empty message text stays an invalid record.
    The target is an agent URI or, since a message to the owner is queued
    like any other (UA2), a ``user:<owner>`` URI.
    """
    rows = connection.execute(
        """SELECT message_id, conversation_id, recipient, idempotency_key,
                  payload, intent, lifecycle, body_dropped_at_ms, body_text_sha256
             FROM sender_copies
            WHERE sender = ?
              AND (idempotency_key = ?
                   OR substr(idempotency_key, 1, length(?) + 1) = ? || ':')
            LIMIT 2""",
        (sender, operation_key, operation_key, operation_key),
    ).fetchall()
    if not rows:
        return {"status": "unknown", "reason": "not-found"}
    if len(rows) != 1:
        return {"status": "unknown", "reason": "invalid-record"}
    (message_id, conversation_id, recipient, stored_key, payload, intent,
     lifecycle, dropped_at_ms, stored_digest) = rows[0]
    if intent != "request" or lifecycle != "durable_service":
        return {"status": "unknown", "reason": "invalid-record"}
    if not all(isinstance(value, str) and value for value in (
        message_id, conversation_id, recipient, stored_key,
    )):
        return {"status": "unknown", "reason": "invalid-record"}
    prefix = f"{operation_key}:"
    if not stored_key.startswith(prefix):
        return {"status": "unknown", "reason": "invalid-record"}
    target, separator, index = stored_key[len(prefix):].rpartition(":")
    addressable = parse_agent_uri(target) is not None or parse_user_uri(target) is not None
    if not separator or index != "0" or not addressable or recipient != target:
        return {"status": "unknown", "reason": "invalid-record"}
    text_digest = _stored_text_digest(payload, dropped_at_ms, stored_digest)
    if text_digest is None or text_digest == _EMPTY_TEXT_DIGEST:
        return {"status": "unknown", "reason": "invalid-record"}
    return {
        "status": "accepted", "commandId": operation_key,
        "conversationId": conversation_id, "messageId": message_id,
    }
