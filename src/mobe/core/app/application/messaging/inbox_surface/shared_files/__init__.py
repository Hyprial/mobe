# Decision record (#2636, conversation files behind a switch):
# - ``compose_conversation_recorder(..., conversation_files=True)`` is the only
#   way to set ``app._conversation_files``; only tests do.  Without it every
#   function here answers None or nothing and the callers run as before.
# - A private message between two people or Agents goes to the conversation file
#   instead of the queue.  What the file cannot say yet stays on the old path:
#   an explicit conversation, several targets, attachments, a recap, and a
#   reply to a message that is not in the file.
# - ``conversations.history`` names a conversation by its ``c.`` id.  The
#   interface takes it, until the page uses the ID both sides share.
# - ``message.ack`` settles one message, ``done`` a position.  An ack is taken
#   only for the oldest unprocessed message, so that it never settles others.
# - The interface has no summary; the first line of the text stands in for it.
# - ``conversations.history`` answers with ``states`` and, when there are any,
#   ``reactions``.  Only the labels in ``_REACTIONS`` are answered; any other
#   label stays in the file and is left out (#2698).
# - What an Agent is told about its own interrupted message is a pending row from
#   the Agent that was interrupted, and the summary says so and why.  Its
#   ``messageId`` is the ID of the notice, which begins with ``interruption.``;
#   reading it gives the original text, and an ack settles only that notice.
# - A message the Agent has started is not listed as pending, so that it is not
#   handed over twice.  It can still be read and acknowledged.
"""The existing message requests on top of the conversation interface."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from mobe.core.domain.messaging.conversations.interface import (
    Conversations,
    InvalidContent,
    Message,
    NotAllowed,
    NotFound,
    OutcomeUnknown,
    Unavailable,
    Unknown,
    Update,
)
from mobe.kernel import DaemonRequestError, ipc_errors, parse_agent_uri, parse_user_uri

JsonObject = dict[str, Any]
_SUMMARY_CHARS = 200
_NOTICE = "interruption."
_REACTIONS = ("like", "heart", "smile", "check")


@dataclass(frozen=True, slots=True)
class _Row:
    created_at_ms: int
    message_id: str
    item: Message | Unknown


def _open(app: Any) -> Conversations | None:
    return getattr(app, "_conversation_files", None)


@contextmanager
def _answers() -> Iterator[None]:
    """The five failures as the error codes the daemon already has."""

    try:
        yield
    except InvalidContent as error:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
    except OutcomeUnknown as error:
        raise DaemonRequestError(
            ipc_errors.SUBMIT_OUTCOME_UNKNOWN, "the message may be saved; send it again with the same key",
            {"commitState": "unknown"},
        ) from error
    except Unavailable as error:
        raise ipc_errors.DaemonUnavailableError("conversation storage is unavailable; retry") from error


def send_to_file(
    app: Any, *, source: str, targets: tuple[str, ...], params: JsonObject, block: JsonObject,
    text: str, operation: str, reply_to: str | None,
) -> JsonObject | None:
    """The answer of ``message.send`` for a private message, or None for the old path."""

    files = _open(app)
    if (
        files is None or len(targets) != 1 or params.get("conversationId") or params.get("resourcePaths")
        or block.get("kind") == "recap" or not (_person(source) and _person(targets[0]))
    ):
        return None
    target = targets[0]
    if parse_agent_uri(target) is not None:
        app._refuse_deleting_agent(target)
    with _answers():
        try:
            written = files.send(source, target, text, operation=operation, reply_to=reply_to)
        except NotFound:
            return None
    return {
        "ok": True,
        "actingPrincipal": source,
        "operationId": operation,
        "conversationId": written.conversation,
        "messageId": written.id,
        "deliveries": [{
            "target": target, "messageId": written.id, "conversationId": written.conversation,
            "accepted": True, "queued": True,
        }],
    }


def history_from_file(app: Any, params: JsonObject, participant: str, document: str) -> JsonObject | None:
    """The ``conversations.history`` page of a conversation that has a file, or None."""

    from ..history import history_answer

    files = _open(app)
    if files is None or not document.startswith("c."):
        return None
    reader = shared = None
    with _answers():
        for reader in app._consumer_read_keys(participant):
            try:
                newest = files.history(reader, document, limit=1)
            except NotAllowed:
                continue
            except NotFound:
                return None
            shared = newest[0].conversation if newest else None
            break
        else:
            raise DaemonRequestError(ipc_errors.CONVERSATION_NOT_MEMBER, "the caller is not in this conversation")
    if shared is None:
        return None

    def read(
        *, after: tuple[int, str] | None = None, before: tuple[int, str] | None = None,
        limit: int = 50, newest_first: bool = False,
    ) -> tuple[_Row, ...]:
        start = {"before": before[1]} if before else {"after": after[1] if after else ""}
        if newest_first and not before:
            start = {}
        with _answers():
            try:
                page = files.history(reader, shared, limit=limit, **start)
            except NotFound as error:
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from error
        rows = tuple(_Row(item.at, item.id, item) for item in page)
        return rows[::-1] if newest_first else rows

    page = history_answer(
        params, read=read, participant=participant, conversation_id=document, classed=True, project=_history_entry,
    )
    return {**page, "legacyConversationId": shared, "recordAvailable": True, "pageCompleteness": "complete"}


def _history_entry(row: _Row) -> JsonObject:
    """One wire entry; a recalled or unknown one names why it has no text."""

    item = row.item
    entry: JsonObject = {
        "kind": "message", "messageId": item.id, "conversationId": item.conversation,
        "createdAtMs": item.at, "origin": {}, "messageClass": "interaction",
    }
    if isinstance(item, Unknown):
        by = item.fields.get("by")
        return {
            **entry, "from": by if isinstance(by, str) else "", "to": "", "intent": "request",
            "message": "", "bodyOmitted": "unknown-kind",
        }
    reactions = [{"label": label, "by": by} for label, by in item.marks if label in _REACTIONS]
    states = [
        {"state": each.state, **({"reason": each.reason} if each.reason else {}),
         **({"agent": each.agent} if each.agent else {})}
        for each in item.states
    ]
    return {
        **entry, "from": item.sender, "to": item.to or item.conversation, "states": states,
        **({"reactions": reactions} if reactions else {}),
        "intent": "reply" if item.reply_to else "request", "message": item.text,
        **({"editedAtMs": item.edited_at} if item.edited_at is not None else {}),
        **({"bodyOmitted": "recalled"} if item.recalled else {}),
    }


def edit_in_file(app: Any, author: str, document: str, message_id: str, text: str) -> JsonObject | None:
    """The answer of ``conversations.block.edit`` for a message in a file.

    The request carries no key, so every call is an operation of its own.
    """

    files = _open(app)
    if files is None:
        return None
    with _answers():
        try:
            files.edit(author, message_id, text, operation=str(uuid4()))
        except NotFound:
            return None
        except NotAllowed as error:
            raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, str(error)) from error
        message = files.find(author, message_id).message
    return {
        "conversationId": document, "blockId": message.id, "kind": "message",
        "message": message.text, "editedAtMs": message.edited_at,
    }


def pending_from_files(app: Any, reader: str) -> list[JsonObject]:
    """Rows of ``message.pending.list`` for what the reader has not processed."""

    files = _open(app)
    if files is None:
        return []
    with _answers():
        waiting = files.updates(reader)
    rows = []
    for update in waiting:
        if update.started:
            continue
        row = _notice_row(update, reader) if update.interrupted else _consumer_row(update.message, reader)
        rows.append({**row, "deliveryId": update.id, "kind": "message"})
    return rows


def body_from_file(app: Any, reader: str, message_id: str) -> JsonObject | None:
    """The answer of ``message.read_body`` for a message in a file."""

    files = _open(app)
    if files is None:
        return None
    with _answers():
        if message_id.startswith(_NOTICE):
            if (notice := _notice(files, reader, message_id)) is None:
                return None
            return {"ok": True, **_notice_row(notice, reader), "message": notice.message.text, "pending": True,
                    "fetched": True}
        try:
            message = files.find(reader, message_id).message
        except (NotAllowed, NotFound):
            return None
        pending = message.id in _waiting(files, reader, message)
    row = _consumer_row(message, reader)
    return {"ok": True, **row, "message": message.text, "pending": pending, "fetched": True}


def ack_in_file(app: Any, reader: str, message_id: str) -> JsonObject | None:
    """The answer of ``message.ack`` for a message in a file."""

    files = _open(app)
    if files is None:
        return None
    with _answers():
        if message_id.startswith(_NOTICE):
            if (notice := _notice(files, reader, message_id)) is None:
                return {"ok": False, "messageId": message_id, "acknowledged": False, "code": "MESSAGE_ALREADY_SETTLED"}
            files.done(reader, notice.position, operation=f"ack:{notice.position}", state="working")
            return {"ok": True, "messageId": message_id, "acknowledged": True}
        try:
            message = files.find(reader, message_id).message
        except (NotAllowed, NotFound):
            return None
        waiting = _waiting(files, reader, message)
        if message.id in waiting and next(iter(waiting)) == message.id:
            files.done(reader, waiting[message.id], operation=f"ack:{waiting[message.id]}")
            return {"ok": True, "messageId": message_id, "acknowledged": True}
    code = ipc_errors.MESSAGE_ACK_UNAVAILABLE if message.id in waiting else "MESSAGE_ALREADY_SETTLED"
    return {"ok": False, "messageId": message_id, "acknowledged": False, "code": code}


def _waiting(files: Conversations, reader: str, message: Message) -> dict[str, str]:
    return {update.id: update.position for update in files.updates(reader, message.conversation, limit=500)}


def _notice(files: Conversations, reader: str, id: str) -> Update | None:
    """The notice of an interruption that this Agent has not settled, or None."""

    return next((update for update in files.updates(reader, limit=500) if update.id == id), None)


def _notice_row(update: Update, reader: str) -> JsonObject:
    row = _consumer_row(update.message, reader)
    stopped = update.interrupted
    return {**row, "messageId": update.id, "from": stopped.agent,
            "summary": f"Interrupted ({stopped.reason}): {row['summary']}"}


def _consumer_row(message: Message, reader: str) -> JsonObject:
    return {
        "messageId": message.id, "conversationId": message.conversation, "from": message.sender, "to": reader,
        "intent": "reply" if message.reply_to else "request",
        "summary": message.text.strip().partition("\n")[0][:_SUMMARY_CHARS],
        "bodyBytes": len(message.text.encode()), "origin": {},
    }


def _person(address: str) -> bool:
    return parse_agent_uri(address) is not None or parse_user_uri(address) is not None
