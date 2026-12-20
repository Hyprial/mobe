"""Durable conversation history over the existing inbox/outbox rows.

One conversation read spans both directions of this node's mail:

* ``inbox`` retains every delivery this node accepted, including rows the
  recipient has already consumed (``consumed = 1``).  A locally delivered
  send leaves one row here whose ``sender`` is the caller, so the caller's
  own outgoing copy is readable too.
* ``outbox`` holds sends that have not been delivered yet.  A row that has
  been delivered is deleted, so it is projected exactly once from the inbox.
* ``sender_copies`` retains one sender-owned copy of each durable outbound
  message.  A delivery to another node never leaves a local inbox row, and
  delivery deletes the outbox row; this table is what keeps the caller's own
  sent message readable after it.  It is only ever filtered by
  ``sender = participant``: a recipient reads its own inbox instead.

Only the two conversational intents are selected.  ``system_notices`` and
``progress_events`` live in separate tables and are never read here.  The
read is a plain ``SELECT`` on a caller-supplied connection; it never fetches,
ACKs or drains anything.

Decision note (plan slice S1, ruling R6): a conversation group also carries
the class of its newest row, so ``conversations.list`` can name it for a
display filter.  The class comes from ``message_class_of`` over the newest
row's own fields (no SQL copy of the rules); the probe it classifies has an
empty payload and a placeholder lifecycle, which no class rule reads.
Decision note (feed/recap direct-message history cutover, 2026-12-13): on first
open before any new writes, ``ensure_history_cutover`` records a one-time
persisted per-source position floor in ``history_cutover`` for ``inbox``
(``MAX(arrival_id)``), ``outbox`` (``MAX(rowid)``) and ``sender_copies``
(``MAX(rowid)``) via ``INSERT OR IGNORE``.  History queries and the recorder
interaction feed skip rows at or below those floors, while ``inbox.arrival_id``
(``AUTOINCREMENT``) and floor-guarded ``rowid`` inserts on ``outbox`` and
``sender_copies`` guarantee new post-switch rows always land above the floor
even if all pre-switch rows are later pruned or removed.  Pre-switch queue
history therefore neither leaks via queue fallback nor gets rerecorded while
delivery, settlement and post-switch visibility remain intact across restarts
without converting or deleting stored rows.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from mobe.core.domain.messaging.delivery import (
    BODY_SOURCES,
    SOURCE_INBOX,
    SOURCE_SENDER_COPY,
    payload_sha256,
)
from mobe.core.domain.messaging.inbox.contracts.api import DeliveryLifecycle, InboxMessage
from mobe.core.domain.messaging.inbox.envelope.columns import envelope_fields
from mobe.core.domain.messaging.inbox.envelope.rules import message_class_of
from mobe.kernel import is_thread_id_segment, reply_message_id

HistoryHydrator = Callable[[sqlite3.Row, InboxMessage], InboxMessage]
HISTORY_PAGE_MAX = 200
HISTORY_READ_LIMIT_MAX = HISTORY_PAGE_MAX + 1
SOURCE_OUTBOX = "outbox"


def history_receipts(
    connection: sqlite3.Connection, sender: str, messages: Sequence[Any],
) -> dict[str, str]:
    """Verify a bounded page against the sender copy and the same local ledger snapshot."""
    if len(messages) > HISTORY_PAGE_MAX:
        raise ValueError("too many history receipt candidates")
    candidates = {message.message_id: message for message in messages}
    if not candidates or len(candidates) != len(messages):
        return {}
    marks = ",".join("?" for _ in candidates)
    rows = connection.execute(
        f"""SELECT s.message_id, s.recipient, s.conversation_id, s.intent, s.created_at_ms,
                   s.idempotency_key, s.payload, s.body_dropped_at_ms, s.body_payload_sha256,
                   s.reply_device, d.state, d.reason
              FROM sender_copies s JOIN delivery_status d ON d.message_id=s.message_id
             WHERE s.sender=? AND s.message_id IN ({marks})
               AND s.lifecycle='durable_service' AND s.intent IN ('request','reply')
               AND s.rowid > COALESCE((SELECT floor_position FROM history_cutover WHERE source='sender_copies'),0)
               AND d.sender=s.sender AND d.recipient=s.recipient AND d.conversation_id=s.conversation_id
               AND d.idempotency_key=s.idempotency_key AND s.idempotency_key<>''
               AND d.recorded_at_ms>=s.created_at_ms AND d.purge_after_ms>?
               AND NOT EXISTS (SELECT 1 FROM outbox WHERE message_id=s.message_id)
               AND NOT EXISTS (SELECT 1 FROM custody WHERE message_id=s.message_id)""",
        (sender, *candidates, time.time_ns() // 1_000_000),
    )
    result = {}
    for row in rows:
        message = candidates[row["message_id"]]
        key = row["idempotency_key"]
        if (
            message.sender != sender or message.recipient != row["recipient"]
            or message.conversation_id != row["conversation_id"] or message.intent != row["intent"]
            or message.created_at_ms != row["created_at_ms"]
            or getattr(message, "idempotency_key", key) != key
            or not re.fullmatch(r"[0-9a-f]{64}", row["reply_device"] or "")
        ):
            continue
        if message.intent == "request":
            if message.message_id != InboxMessage.direct_request_id(sender, key):
                continue
        elif not key.startswith("reply:") or not key[6:] or message.message_id != reply_message_id(key[6:]):
            continue
        digest = payload_sha256(message.payload)
        if getattr(message, "payload_sha256", digest) != digest:
            continue
        if row["body_dropped_at_ms"] is None and message.payload != row["payload"]:
            continue
        if row["body_dropped_at_ms"] is not None or row["body_payload_sha256"] is not None:
            if digest != row["body_payload_sha256"]:
                continue
        if row["state"] == "fetched" and row["reason"] == "ACK_RECEIVED":
            result[message.message_id] = "delivered"
        elif row["state"] == "expired" and row["reason"] == "TTL_EXPIRED":
            result[message.message_id] = "expired"
    return result


def ensure_history_cutover(connection: sqlite3.Connection) -> None:
    """Create the cutover floor table and record per-source floors once."""

    connection.execute(
        """CREATE TABLE IF NOT EXISTS history_cutover (
               source TEXT PRIMARY KEY,
               floor_position INTEGER NOT NULL
           )"""
    )
    for source, table, column in (
        (SOURCE_INBOX, "inbox", "arrival_id"),
        (SOURCE_OUTBOX, "outbox", "rowid"),
        (SOURCE_SENDER_COPY, "sender_copies", "rowid"),
    ):
        connection.execute(
            f"""INSERT OR IGNORE INTO history_cutover(source, floor_position)
                VALUES (?, COALESCE((SELECT MAX({column}) FROM {table}), 0))""",
            (source,),
        )


def history_cutover_floors(connection: sqlite3.Connection) -> dict[str, int]:
    """Return the persisted per-source history cutover floors."""

    rows = connection.execute(
        "SELECT source, floor_position FROM history_cutover"
    ).fetchall()
    floors = {SOURCE_INBOX: 0, SOURCE_OUTBOX: 0, SOURCE_SENDER_COPY: 0}
    for source, position in rows:
        key = str(source)
        if key in floors:
            floors[key] = int(position)
    return floors


def history_cutover_floor(connection: sqlite3.Connection, source: str) -> int:
    """Return the persisted history cutover floor for one source."""

    row = connection.execute(
        "SELECT floor_position FROM history_cutover WHERE source = ?", (source,)
    ).fetchone()
    return 0 if row is None else int(row[0])


def interaction_after_floor(
    connection: sqlite3.Connection, source: str, after: int
) -> int:
    """Clamp a valid non-negative interaction cursor to the cutover floor."""

    if source in BODY_SOURCES and type(after) is int and after >= 0:
        return max(after, history_cutover_floor(connection, source))
    return after


def interaction_position_cutover(
    connection: sqlite3.Connection, source: str, position: int
) -> bool:
    """Whether *position* in *source* is at or below the cutover floor."""

    return (
        source in BODY_SOURCES
        and type(position) is int
        and position <= history_cutover_floor(connection, source)
    )

#: ``source_rank`` orders the three stored facts about one message id:
#: a retained inbox copy (0) is the two-ended delivery fact; a pending outbox
#: row (1) exists only until delivery; the sender-owned copy (2) outlives the
#: outbox row and carries the caller's side of a remote delivery.  A row is
#: projected only from its lowest-ranked source, so every message id appears
#: at most once.
#: The keyset bounds can be applied from either end.  ``after`` walks
#: forward (v1 pagination and the v2 ``after`` mode); ``before`` walks
#: backward (v2 ``tail`` and ``older``).  A page is always returned in the
#: requested direction so the caller can reverse tail/older pages into
#: stable oldest-first order.  ``{direction}`` is replaced with a literal
#: ``ASC``/``DESC``, never with caller input.
_HISTORY_QUERY_TEMPLATE = """
WITH candidates AS (
    SELECT 0 AS source_rank,
           message_id, conversation_id, sender, recipient, payload, intent,
           lifecycle, idempotency_key, created_at_ms, message_expires_at_ms,
           INBOX_REPLY_DEVICE, origin_node, thread_id, conversation_cell_id, message_class,
           arrival_id AS body_position, body_dropped_at_ms,
           body_payload_sha256, body_ref
      FROM inbox
     WHERE conversation_id = ?
       AND intent IN ('request', 'reply')
       AND (sender = ? OR recipient = ?)
       AND arrival_id > ?
    UNION ALL
    SELECT 1 AS source_rank,
           message_id, conversation_id, sender, recipient, payload, intent,
           lifecycle, idempotency_key, created_at_ms, message_expires_at_ms,
           OUTBOX_REPLY_DEVICE, NULL AS origin_node, thread_id, conversation_cell_id, message_class,
           NULL AS body_position, NULL AS body_dropped_at_ms,
           NULL AS body_payload_sha256, NULL AS body_ref
      FROM outbox
     WHERE conversation_id = ?
       AND intent IN ('request', 'reply')
       AND (sender = ? OR recipient = ?)
       AND rowid > ?
    UNION ALL
    SELECT 2 AS source_rank,
           message_id, conversation_id, sender, recipient, payload, intent,
           lifecycle, idempotency_key, created_at_ms, message_expires_at_ms,
           COPY_REPLY_DEVICE, NULL AS origin_node, thread_id, conversation_cell_id, message_class,
           rowid AS body_position, body_dropped_at_ms,
           body_payload_sha256, body_ref
      FROM sender_copies
     WHERE conversation_id = ?
       AND intent IN ('request', 'reply')
       AND sender = ?
       AND rowid > ?
)
SELECT * FROM candidates AS candidate
 WHERE (candidate.source_rank = 0
        OR (candidate.source_rank = 1
            AND NOT EXISTS (
                SELECT 1 FROM inbox AS retained
                 WHERE retained.message_id = candidate.message_id
                   AND retained.arrival_id > ?
            ))
        OR (candidate.source_rank = 2
            AND NOT EXISTS (
                SELECT 1 FROM inbox AS retained
                 WHERE retained.message_id = candidate.message_id
                   AND retained.arrival_id > ?
            )
            AND NOT EXISTS (
                SELECT 1 FROM outbox AS pending
                 WHERE pending.message_id = candidate.message_id
                   AND pending.rowid > ?
            )))
   AND (? IS NULL
        OR created_at_ms > ?
        OR (created_at_ms = ? AND message_id > ?))
   AND (? IS NULL
        OR created_at_ms < ?
        OR (created_at_ms = ? AND message_id < ?))
 ORDER BY created_at_ms {direction}, message_id {direction}
 LIMIT ?
"""
_HISTORY_QUERY_ASC = _HISTORY_QUERY_TEMPLATE.format(direction="ASC")
_HISTORY_QUERY_DESC = _HISTORY_QUERY_TEMPLATE.format(direction="DESC")


def _history_query(connection: sqlite3.Connection, *, newest_first: bool) -> str:
    query = _HISTORY_QUERY_DESC if newest_first else _HISTORY_QUERY_ASC
    projections = {}
    for table, token in (("inbox", "INBOX_REPLY_DEVICE"), ("outbox", "OUTBOX_REPLY_DEVICE"), ("sender_copies", "COPY_REPLY_DEVICE")):
        columns = {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
        projections[token] = "reply_device" if "reply_device" in columns else "NULL AS reply_device"
    for token, projection in projections.items():
        query = query.replace(token, projection)
    return query

_GROUPS_QUERY = """
WITH candidates AS (
    SELECT 0 AS source_rank, message_id, conversation_id, sender, recipient,
           created_at_ms, thread_id, intent, idempotency_key, message_class
      FROM inbox
     WHERE intent IN ('request', 'reply')
       AND (sender = ? OR recipient = ?)
       AND arrival_id > ?
    UNION ALL
    SELECT 1 AS source_rank, message_id, conversation_id, sender, recipient,
           created_at_ms, thread_id, intent, idempotency_key, message_class
      FROM outbox
     WHERE intent IN ('request', 'reply')
       AND (sender = ? OR recipient = ?)
       AND rowid > ?
    UNION ALL
    SELECT 2 AS source_rank, message_id, conversation_id, sender, recipient,
           created_at_ms, thread_id, intent, idempotency_key, message_class
      FROM sender_copies
     WHERE intent IN ('request', 'reply')
       AND sender = ?
       AND rowid > ?
), visible AS (
    SELECT * FROM candidates AS candidate
     WHERE candidate.source_rank = 0
        OR (candidate.source_rank = 1
            AND NOT EXISTS (
                SELECT 1 FROM inbox AS retained
                 WHERE retained.message_id = candidate.message_id
                   AND retained.arrival_id > ?
            ))
        OR (candidate.source_rank = 2
            AND NOT EXISTS (
                SELECT 1 FROM inbox AS retained
                 WHERE retained.message_id = candidate.message_id
                   AND retained.arrival_id > ?
            )
            AND NOT EXISTS (
                SELECT 1 FROM outbox AS pending
                 WHERE pending.message_id = candidate.message_id
                   AND pending.rowid > ?
            ))
), ranked AS (
    SELECT conversation_id, sender, recipient, thread_id, created_at_ms,
           message_id, intent, idempotency_key, message_class,
           COUNT(*) OVER grouped AS messages,
           ROW_NUMBER() OVER (
               PARTITION BY conversation_id, sender, recipient, thread_id
               ORDER BY created_at_ms DESC, message_id DESC
           ) AS newest
      FROM visible
    WINDOW grouped AS (
        PARTITION BY conversation_id, sender, recipient, thread_id
    )
)
SELECT conversation_id, sender, recipient, created_at_ms, message_id, messages,
       thread_id, intent, idempotency_key, message_class
  FROM ranked
 WHERE newest = 1
 ORDER BY conversation_id, sender, recipient, thread_id
"""


@dataclass(frozen=True, slots=True)
class ConversationGroup:
    """One (legacy conversation, sender, recipient, stored thread) group.

    ``thread_id`` is the row's stored ``thread_id`` envelope column when it
    holds a ``t.`` id, else None (the reader then infers the thread from the
    two ends, as the recorder does).  ``message_class`` is the class value
    of the newest row.
    """

    conversation_id: str
    sender: str
    recipient: str
    last_created_at_ms: int
    last_message_id: str
    messages: int
    thread_id: str | None = None
    message_class: str | None = None


def _newest_class(row: Any) -> str:
    stamp = envelope_fields({"message_class": row[9]})["message_class"]
    probe = InboxMessage(
        message_id=str(row[4]),
        conversation_id=str(row[0]),
        sender=str(row[1]),
        recipient=str(row[2]),
        payload=b"",
        intent=str(row[7]),
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=int(row[3]),
        idempotency_key=row[8] if isinstance(row[8], str) else None,
        message_class=stamp,
    )
    return message_class_of(probe).value


def conversation_groups(
    connection: sqlite3.Connection, *, participant: str
) -> tuple[ConversationGroup, ...]:
    """Every conversational group *participant* is one end of.

    The rows are the ones ``conversation_messages`` would page for each
    legacy conversation (the same intents and source ranks), so a message
    stored both as an inbox row and as a sender copy on this node counts
    once.  Rows are grouped by their stored ``thread_id`` too, so a stamped
    thread is never folded into the inferred one.  Each group carries its
    row count, its newest row by ``(created_at_ms, message_id)`` and that
    row's class; no payload is read.
    """

    if not isinstance(participant, str) or not participant:
        raise ValueError("participant must be a non-empty string")
    floors = history_cutover_floors(connection)
    inbox_floor, outbox_floor, copy_floor = (
        floors[SOURCE_INBOX], floors[SOURCE_OUTBOX], floors[SOURCE_SENDER_COPY],
    )
    rows = connection.execute(
        _GROUPS_QUERY,
        (
            participant, participant, inbox_floor,
            participant, participant, outbox_floor,
            participant, copy_floor,
            inbox_floor, inbox_floor, outbox_floor,
        ),
    ).fetchall()
    return tuple(
        ConversationGroup(
            conversation_id=str(row[0]),
            sender=str(row[1]),
            recipient=str(row[2]),
            last_created_at_ms=int(row[3]),
            last_message_id=str(row[4]),
            messages=int(row[5]),
            thread_id=(
                row[6]
                if isinstance(row[6], str) and is_thread_id_segment(row[6])
                else None
            ),
            message_class=_newest_class(row),
        )
        for row in rows
    )


def conversation_messages(
    connection: sqlite3.Connection,
    *,
    participant: str,
    conversation_id: str,
    after: tuple[int, str] | None = None,
    before: tuple[int, str] | None = None,
    limit: int = 50,
    newest_first: bool = False,
    hydrate: HistoryHydrator | None = None,
) -> tuple[InboxMessage, ...]:
    """Return one bounded, stable page of a participant's conversation.

    ``after`` and ``before`` are keyset positions
    ``(created_at_ms, message_id)``; they are mutually exclusive and both
    strict.  ``limit`` is the page size (the caller may ask for
    ``HISTORY_PAGE_MAX + 1`` to detect a following page).
    ``newest_first`` selects the direction of the walk: it returns the
    newest rows (descending) that satisfy the bounds, which the caller
    reverses when it needs oldest-first presentation.  A row is visible
    only when the conversation matches and the participant is one of its
    two ends.  ``hydrate``, when given, restores a released body from the
    row's ``body_*`` columns; without it every row is returned as stored.
    """

    if not isinstance(participant, str) or not participant:
        raise ValueError("participant must be a non-empty string")
    if not isinstance(conversation_id, str) or not conversation_id:
        raise ValueError("conversation_id must be a non-empty string")
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or limit < 1
        or limit > HISTORY_READ_LIMIT_MAX
    ):
        raise ValueError(f"limit must be an integer in 1..{HISTORY_READ_LIMIT_MAX}")
    if not isinstance(newest_first, bool):
        raise ValueError("newest_first must be a boolean")
    if after is not None and before is not None:
        raise ValueError("after and before are mutually exclusive")
    after_ms, after_id = _history_position(after, name="after")
    before_ms, before_id = _history_position(before, name="before")
    floors = history_cutover_floors(connection)
    inbox_floor = floors[SOURCE_INBOX]
    outbox_floor = floors[SOURCE_OUTBOX]
    copy_floor = floors[SOURCE_SENDER_COPY]

    rows = connection.execute(
        _history_query(connection, newest_first=newest_first),
        (
            conversation_id,
            participant,
            participant,
            inbox_floor,
            conversation_id,
            participant,
            participant,
            outbox_floor,
            conversation_id,
            participant,
            copy_floor,
            inbox_floor,
            inbox_floor,
            outbox_floor,
            after_ms,
            after_ms,
            after_ms,
            after_id,
            before_ms,
            before_ms,
            before_ms,
            before_id,
            limit,
        ),
    ).fetchall()
    if hydrate is None:
        return tuple(history_message(row) for row in rows)
    return tuple(hydrate(row, history_message(row)) for row in rows)


def _history_position(
    value: tuple[int, str] | None, *, name: str
) -> tuple[int | None, str | None]:
    if value is None:
        return None, None
    if not isinstance(value, tuple) or len(value) != 2:
        raise ValueError(f"{name} must be a (created_at_ms, message_id) pair")
    position_ms, position_id = value
    if (
        isinstance(position_ms, bool)
        or not isinstance(position_ms, int)
        or position_ms < 0
    ):
        raise ValueError(
            f"{name} created_at_ms must be a non-negative integer"
        )
    if not isinstance(position_id, str) or not position_id:
        raise ValueError(f"{name} message_id must be a non-empty string")
    return position_ms, position_id


def history_message(row: sqlite3.Row) -> InboxMessage:
    """Decode one inbox/outbox/sender-copy row selected by the query."""

    message_expires_at_ms = row["message_expires_at_ms"]
    origin_node = row["origin_node"]
    return InboxMessage(
        message_id=str(row["message_id"]),
        conversation_id=str(row["conversation_id"]),
        sender=str(row["sender"]),
        recipient=str(row["recipient"]),
        payload=bytes(row["payload"]),
        intent=str(row["intent"]),
        lifecycle=DeliveryLifecycle(str(row["lifecycle"])),
        created_at_ms=int(row["created_at_ms"]),
        idempotency_key=row["idempotency_key"],
        origin_node=None if origin_node is None else str(origin_node),
        expires_at_ms=(
            None if message_expires_at_ms is None else int(message_expires_at_ms)
        ),
        reply_device=(
            None if row["reply_device"] is None else str(row["reply_device"])
        ),
        **envelope_fields(row),
    )
