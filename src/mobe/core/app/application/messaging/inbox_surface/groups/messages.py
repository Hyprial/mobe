"""Group sends and group replies: one entry in the group document (slice GC3).

Decision notes (group chat design draft §3.6, §3.7; owner decisions §10;
brief GC3):

- ``message.send`` with a ``g.`` ``conversationId`` is a group send.  It
  appends ONE interaction entry to the group document, keyed by its message
  id, whoever the members are, and queues nothing: no inbox or outbox row,
  no sender copy, no send-link plan, no dispatch gate.  Delivery to members
  and their wake are GC4's group intake, which reads the document.
- ``to`` is omitted or empty for a group send; a non-empty ``to`` with a
  group id is ``INVALID_ARGUMENT``, so no caller believes it addressed a
  subset.  The fields that only mean something for a 1:1 delivery
  (``_DIRECT_ONLY``: attachments, dispatch role and gates, relay, topic and
  an adapter's metadata) are refused with a group id rather than dropped.  ``mentions`` is accepted only with a group id.
- The author is the group member id of the authenticated sender.
  The bound local UID maps to the owner member.  The author must be a current
  member (``CONVERSATION_NOT_MEMBER``) of the conversation's root group.
- Message id: ``uuid5(NAMESPACE_URL, "mobe:send:<operationId>:<g.id>:0")``,
  the agent-target formula with the group id as target.  The same key from
  the same author is a replay: nothing is written and the one delivery says
  ``duplicate: true``. Replays require current membership. The same key from another author
  names a message that is not the caller's and is ``INVALID_ARGUMENT``; so is the same key
  with other content (#2762), compared with the entry as first written, before block edits.
- ``mentions`` are member ids of current members, each once.  ``replyTo``
  names an interaction entry of this group; ``replyTo.from`` and the
  excerpt (the first 120 characters of its text) are copied into the new
  entry from this daemon's read of the document.
- ``createdAtMs`` is the clock, but never earlier than one millisecond
  after the newest entry read (GC2's stamp), so on one machine an answer is
  always ordered after what it answers.  The body is the UTF-8 text and
  ``payloadSha256`` its digest.  An entry whose line would exceed the
  record's ``ENTRY_MAX_BYTES`` is refused: the document is the only copy.
- The answer is direct send's shape with exactly one delivery whose target
  is the group id; ``accepted`` means the entry was appended and read back,
  ``queued`` is always false.
- A reply to a pending row whose conversation is a group (GC4 writes such
  rows) is a group entry, never a 1:1 message: it replies to the group
  message the row carries under ``ROW_GROUP_MESSAGE`` (``groupMessageId``)
  and its id is ``reply_message_id(<row id>)``, so two members replying to
  one message write two entries.  The caller must still be a member.  A row
  that names no message of the group cannot be answered here
  (``MESSAGE_REPLY_UNAVAILABLE``).  The row is acknowledged by
  ``message.reply`` itself after the entry is written, at the reply path's
  one acknowledgement site; this module never touches the inbox.  A retry
  after the acknowledgement answers the same reply when the document
  already holds it.
- ``append_message`` is the one place a group message entry is written on
  this daemon; slice GC4 delivers the entry it wrote from there
  (``delivery.deliver_written``), after the write and never failing it.
  ``reply_in_group`` computes ``mentions`` via ``_reply_mentions``: unless
  ``no_mention`` is true, it includes the replied-to author when that author
  is a current ``agent`` member distinct from the replier, deduplicated with
  any explicit ``mentions`` (which must name current members via ``_mentions``).
  Wake rules in ``wake.py`` stay untouched and wake only ``entry.mentions``.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from mobe.core.domain.messaging.conversations.groups import (
    CLASS_INTERACTION,
    MEMBER_AGENT,
    GroupEntry,
    GroupLog,
    GroupState,
    ReplyTo,
)
from mobe.core.domain.messaging.interface import (
    ENTRY_MAX_BYTES,
    BlockOverlays,
    DeliveryLifecycle,
    FeedReplyUnavailable,
    GroupRead,
    InboxContentInvalid,
    InboxMessage,
    validate_message_content,
)
from mobe.kernel import DaemonRequestError, ipc_errors, message_limits, reply_message_id

from .delivery import ROW_GROUP_MESSAGE, deliver_written
from .history import interaction_content
from .members import member_id_of
from .requests import _member_read, _not_member, _stamp, _write_read, _writer, group_log

EXCERPT_CHARS = 120
_DIRECT_ONLY = ("resourcePaths", "role", "relay", "topic", "providerMetadata",
                "first_output_eta", "human_gates")


def _invalid(message: str) -> DaemonRequestError:
    return DaemonRequestError(ipc_errors.INVALID_ARGUMENT, message)


def _encode_utf8(text: str) -> bytes:
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise _invalid("message must be valid UTF-8") from None


def _mentions(value: object, state: GroupState) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise _invalid("mentions must be an array of member ids")
    if len(set(value)) != len(value):
        raise _invalid("mentions names a member twice")
    strangers = [item for item in value if state.member(item) is None]
    if strangers:
        raise _invalid(f"mentions must name current members of the group: {strangers[0]!r}")
    return tuple(value)


def _excerpt(entry: GroupEntry, overlays: BlockOverlays) -> str:
    content = interaction_content(entry, overlays)
    return content["message"][:EXCERPT_CHARS]


def _replied(entries: tuple[GroupEntry, ...], message_id: str) -> GroupEntry | None:
    return next(
        (entry for entry in entries
         if entry.entry_id == message_id and entry.message_class == CLASS_INTERACTION),
        None,
    )


def overlong_entry(entry: GroupEntry, joins: frozenset[str] = frozenset()) -> message_limits.Overlong | None:
    """The first identifier or name of a group entry over the shared length limit.

    One list for the sender of an entry and for a device that receives it.
    Stored documents are read without it.  A join id in *joins*, one the
    group's own membership holds, is accepted.
    """

    grant = entry.system
    member = grant.member if grant else None
    reply = entry.reply_to
    return message_limits.overlong_field(
        ids={
            "entryId": entry.entry_id,
            "conversationId": entry.conversation_id,
            "from": entry.sender,
            "writer": entry.writer,
            "fromAddress": entry.from_address,
            "intent": entry.intent,
            "operationKeySha256": entry.operation_key_sha256,
            "payloadSha256": entry.payload_sha256,
            "senderJoin": None if entry.sender_join in joins else entry.sender_join,
            "mentionJoins": tuple(join for join in entry.mention_joins if join not in joins),
            "replyTo.messageId": reply.message_id if reply else None,
            "replyTo.from": reply.sender if reply else None,
            "system.memberId": grant.member_id if grant else None,
            "system.member.addedBy": member.added_by if member else None,
            "system.member.address": member.address if member else None,
        },
        names={
            "replyTo.excerpt": reply.excerpt if reply else None,
            "system.member.displayName": member.display_name if member else None,
            "system.title": grant.title if grant else None,
        },
        mentions=entry.mentions,
    )


def _refuse_overlong_local(entry: GroupEntry) -> None:
    """Refuse an entry this daemon built that a peer would not take; nothing is written.

    The entry's join ids come from the group's own membership, so they pass.
    """

    found = overlong_entry(entry, frozenset(join for join in (entry.sender_join, *entry.mention_joins) if join))
    if found is not None:
        raise message_limits.refusal(found)


def _local_entry_line(entry: GroupEntry) -> str:
    try:
        validate_message_content(InboxMessage(
            message_id=entry.entry_id,
            conversation_id=entry.conversation_id,
            sender=entry.from_address if entry.from_address is not None else entry.sender,
            recipient=entry.conversation_id,
            payload=entry.body,
            intent=entry.intent if entry.intent is not None else "request",
            lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            created_at_ms=entry.created_at_ms,
            summary=entry.summary,
        ))
    except InboxContentInvalid as error:
        raise DaemonRequestError(error.code, str(error)) from None
    try:
        json.dumps(entry.to_json(), ensure_ascii=False).encode("utf-8")
        line = entry.to_line()
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise DaemonRequestError(ipc_errors.INBOX_CONTENT_INVALID, "group entry cannot be encoded") from None
    if GroupEntry.from_line(line) is None:
        raise DaemonRequestError(ipc_errors.INBOX_CONTENT_INVALID, "group entry has invalid content")
    return line


def append_message(
    app: Any, log: GroupLog, entry: GroupEntry, *, feed_block_id: str | None = None,
    validate_local: bool = False,
) -> GroupEntry:
    """Append one message entry and deliver it; the entry as the document now holds it."""

    if validate_local:
        _refuse_overlong_local(entry)
    line = _local_entry_line(entry) if validate_local else entry.to_line()
    if len(line.encode("utf-8")) > ENTRY_MAX_BYTES:
        raise _invalid("the message is too large for the group document")
    try:
        read = _write_read(log, entry.conversation_id, [entry], feed_block_id=feed_block_id)
    except GroupLog.MembershipChanged:
        raise _not_member(entry.conversation_id) from None
    except GroupLog.MemberConflict as error:
        raise _invalid(str(error)) from None
    except FeedReplyUnavailable:
        raise DaemonRequestError(
            ipc_errors.BLOCK_NOT_FOUND, "this group has no matching published recap",
            {"conversationId": entry.conversation_id, "blockId": feed_block_id},
        ) from None
    stored = next((item for item in read.entries if item.entry_id == entry.entry_id), entry)
    written = read.entry_for(entry.sender, stored)
    if written is None:
        return entry
    if not read.pending and (not read.group_id or written.mention_joins):
        deliver_written(app, written, read.state, projection=read)
    return written


def _message(app: Any, read: GroupRead, *, group_id: str, entry_id: str,
             author: str, sender: str, text: str, summary: str,
             reply_to: GroupEntry | None, mentions: tuple[str, ...],
             operation_id: str | None = None, kind: str = "message", tags: tuple[str, ...] = ()) -> GroupEntry:
    body = _encode_utf8(text)
    joins = dict(read.state.join_ids)
    return GroupEntry(
        entry_id=entry_id,
        kind=kind,
        tags=tags,
        conversation_id=group_id,
        message_class=CLASS_INTERACTION,
        sender=author,
        sender_join=joins[author],
        created_at_ms=max(read.state.created_at_ms + 1, _stamp(read.timeline)),
        recorded_at_ms=time.time_ns() // 1_000_000,
        writer=_writer(app),
        from_address=sender,
        intent="request" if reply_to is None else "reply",
        summary=summary,
        body=body,
        payload_sha256=hashlib.sha256(body).hexdigest(),
        reply_to=None if reply_to is None else ReplyTo(
            reply_to.entry_id, reply_to.sender, _excerpt(reply_to, read.overlays)),
        mentions=mentions,
        operation_key_sha256=(
            hashlib.sha256((operation_id or entry_id).encode("utf-8")).hexdigest()
            if kind == "recap" else None
        ),
        mention_joins=tuple(joins[mid] for mid in mentions),
    )


def _send_answer(sender: str, operation_id: str, group_id: str, message_id: str,
                 *, duplicate: bool) -> dict[str, Any]:
    delivery: dict[str, Any] = {
        "target": group_id, "messageId": message_id, "conversationId": group_id,
        "accepted": True, "queued": False,
    }
    if duplicate:
        delivery["duplicate"] = True
    return {
        "ok": True,
        "actingPrincipal": sender,
        "operationId": operation_id,
        "conversationId": group_id,
        "messageId": message_id,
        "deliveries": [delivery],
    }


def _other_content(stored: GroupEntry, params: dict[str, Any], *, text: str,
                   summary: str, block: dict[str, Any]) -> bool:
    """Whether a repeated key carries other content than the entry it names.

    The order of ``mentions`` is content: the same members in another order
    count as different.  An entry line may omit its body but always carries
    ``payloadSha256``, so the text of such an entry is compared by digest.
    """

    body = text.encode("utf-8", "surrogatepass")
    replied = None if stored.reply_to is None else stored.reply_to.message_id
    return (
        (stored.body != body if stored.body_omitted is None
         else stored.payload_sha256 != hashlib.sha256(body).hexdigest())
        or (bool(stored.summary) and stored.summary != summary)
        or replied != params.get("replyTo")
        or list(stored.mentions) != (params.get("mentions") or [])
        or (stored.kind, tuple(stored.tags)) != (block.get("kind", "message"), tuple(block.get("tags", ())))
    )


def require_group_sender(group_id: str, author: str | None, member) -> None:
    if author is None or member(author) is None:
        raise _not_member(group_id)


def send_to_group(app: Any, params: dict[str, Any], *, sender: str,
                  summary: str, block: dict[str, Any], recorded_message_id: str | None = None) -> dict[str, Any]:
    """``message.send`` to a group: one entry in its document."""

    group_id = str(params["conversationId"])
    targets = params.get("to")
    if targets is not None and targets != []:
        raise _invalid("a group send takes no to: the members are the group's; "
                       "name members with mentions")
    for field in _DIRECT_ONLY:
        if params.get(field) not in (None, []):
            raise _invalid(f"{field} is not supported for a group conversation")
    text = params.get("message")
    if not isinstance(text, str) or not text:
        raise _invalid("message is required")
    author = member_id_of(app, sender)
    log = group_log(app)
    read, state, _ = _member_read(app, group_id, author, complete=True)
    entries = read.for_member(author).entries
    operation_id = str(params.get("idempotencyKey") or uuid4())
    entry_id = recorded_message_id or str(uuid5(NAMESPACE_URL, f"mobe:send:{operation_id}:{group_id}:0"))
    stored = next((entry for entry in entries if entry.entry_id == entry_id), None)
    if stored is not None:
        if stored.sender != author:
            raise _invalid("idempotencyKey already names another sender's message")
        if _other_content(stored, params, text=text, summary=summary, block=block):
            raise _invalid("idempotencyKey already names a message with different content; "
                           "the new content was not sent")
        return _send_answer(sender, operation_id, group_id, entry_id, duplicate=True)
    feed_block_id = params.get("feedBlockId")
    if feed_block_id is not None and (not params.get("replyTo") or block.get("kind", "message") != "message"):
        raise _invalid("feedBlockId requires a message reply to the published recap or its thread")
    mentions = _mentions(params.get("mentions"), state)
    reply_to = None
    if params.get("replyTo") is not None:
        reply_to = _replied(entries, str(params["replyTo"]))
        if reply_to is None:
            raise _invalid("replyTo must name a message of this group")
    entry = _message(app, read, group_id=group_id, entry_id=entry_id, author=author,
                     sender=sender, text=text, summary=summary, reply_to=reply_to,
                     mentions=mentions, operation_id=operation_id,
                     kind=block.get("kind", "message"), tags=tuple(block.get("tags", ())))
    append_message(app, log, entry, feed_block_id=feed_block_id, validate_local=True)
    return _send_answer(sender, operation_id, group_id, entry_id, duplicate=False)


def _row_group_message(row: Any) -> str | None:
    try:
        payload = json.loads(row.payload)
    except (TypeError, ValueError, RecursionError):
        return None
    value = payload.get(ROW_GROUP_MESSAGE) if isinstance(payload, dict) else None
    return value if isinstance(value, str) and value else None


def _unanswerable(message: str) -> DaemonRequestError:
    return DaemonRequestError(ipc_errors.MESSAGE_REPLY_UNAVAILABLE, message)


def _reply_mentions(
    replied: GroupEntry,
    state: GroupState,
    *,
    author: str,
    mentions: object,
    no_mention: bool,
) -> tuple[str, ...]:
    """Mentions for a group reply: the replied-to agent author by default, plus explicit ones."""

    explicit = _mentions(mentions, state)
    default: tuple[str, ...] = ()
    if not no_mention:
        replied_member = state.member(replied.sender)
        if (
            replied_member is not None
            and replied_member.kind == MEMBER_AGENT
            and replied_member.member_id != author
        ):
            default = (replied_member.member_id,)
    return tuple(dict.fromkeys((*default, *explicit)))


def reply_in_group(
    app: Any,
    *,
    sender: str,
    row: Any,
    text: str,
    summary: str,
    pending: bool,
    mentions: object = None,
    no_mention: bool = False,
) -> GroupEntry:
    """The group entry answering the group row *row*; written when *pending*.

    A row that is no longer pending answers only the reply the document
    already holds (a retry after the acknowledgement).
    """

    group_id = str(row.conversation_id)
    log = group_log(app)
    entry_id = reply_message_id(row.message_id)
    author = member_id_of(app, sender)
    read, state, _ = _member_read(app, group_id, author, complete=True)
    entries = read.for_member(author).entries
    stored = next((entry for entry in entries if entry.entry_id == entry_id), None)
    if stored is not None and stored.sender == author:
        return stored
    if not pending:
        raise _unanswerable("pending message was not found")
    group_message = _row_group_message(row)
    replied = None if group_message is None else _replied(entries, group_message)
    if replied is None:
        raise _unanswerable("the pending message names no message of its group")
    resolved_mentions = _reply_mentions(
        replied, state, author=author, mentions=mentions, no_mention=no_mention
    )
    entry = _message(app, read, group_id=group_id, entry_id=entry_id, author=author,
                     sender=sender, text=text, summary=summary, reply_to=replied,
                     mentions=resolved_mentions, operation_id=entry_id)
    return append_message(app, log, entry, validate_local=True)


def group_reply_answer(row_id: str, entry: GroupEntry, acknowledged: Any) -> dict[str, Any]:
    """``message.reply``'s answer for a group reply; *acknowledged* is the ack result or None."""

    ok = True if acknowledged is None else bool(acknowledged.acknowledged)
    code = None if acknowledged is None else acknowledged.code
    return {
        "ok": ok,
        "messageId": row_id,
        "replyMessageId": entry.entry_id,
        "replied": True,
        "acknowledged": ok,
        "queued": False,
        **({"code": code} if code else {}),
    }


__all__ = [
    "EXCERPT_CHARS",
    "ROW_GROUP_MESSAGE",
    "append_message",
    "group_reply_answer",
    "reply_in_group",
    "send_to_group",
]
