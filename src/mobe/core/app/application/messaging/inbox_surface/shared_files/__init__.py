# Decision record (#2636, conversation files behind a switch):
# - ``compose_conversation_recorder(..., conversation_files=True)`` is the only
#   way to set ``app._conversation_files``; only tests do.  Without it every
#   function here answers None or nothing and the callers run as before.
# - A private message between two people or Agents goes to the conversation file
#   instead of the queue.  What the file cannot say yet stays on the old path:
#   an explicit conversation, several targets, attachments, a recap, and a
#   reply to a message that is not in the file.
# - ``conversations.history`` names a conversation by its ``c.`` id, which this
#   device derives from the two ends; the interface names it by the ID both
#   sides share.  ``watch`` tells which conversations have content, and one
#   message of each gives the ends.
# - ``message.ack`` settles one message, ``done`` a position.  An ack is taken
#   only for the oldest unprocessed message, so that it never settles others.
# - The interface has no summary; the first line of the text stands in for it.
"""The existing message requests on top of the conversation interface."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import threading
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
)
from mobe.kernel import DaemonRequestError, ipc_errors, parse_agent_uri, parse_user_uri

JsonObject = dict[str, Any]
_SUMMARY_CHARS = 200


class ConversationFilesSwitch:
    """The conversations of this daemon and their ``c.`` ids."""

    def __init__(self, conversations: Conversations) -> None:
        self.conversations = conversations
        self._lock = threading.Lock()
        self._watching = False
        self._fresh: set[str] = set()
        self._names: dict[str, str] = {}

    def watch(self) -> None:
        with self._lock:
            start, self._watching = not self._watching, True
        if start:
            try:
                self.conversations.watch(self._fresh.add)
            except BaseException:
                self._watching = False
                raise

    def name(self, app: Any, document: str, readers: tuple[str, ...]) -> tuple[str, str] | None:
        """The shared ID behind a ``c.`` id and the reader's address in it."""

        from ..history import _thread_key, conversation_authority
        from mobe.core.domain.messaging.interface import conversation_cell_id, row_conversation

        self.watch()
        for shared in tuple(self._fresh):
            for reader in readers:
                try:
                    first = self.conversations.history(reader, shared, after="", limit=1)
                except (NotAllowed, NotFound):
                    continue
                if first and isinstance(first[0], Message) and first[0].to is not None:
                    thread, _ = row_conversation(first[0].sender, first[0].to, None, _thread_key(app))
                    if thread is not None:
                        cell = conversation_cell_id(conversation_authority(app), thread, shared)
                        self._names[cell] = shared
                        self._fresh.discard(shared)
                break
        shared = self._names.get(document)
        if shared is None:
            return None
        for reader in readers:
            try:
                self.conversations.history(reader, shared, limit=1)
            except NotAllowed:
                continue
            return shared, reader
        raise DaemonRequestError(
            ipc_errors.CONVERSATION_NOT_MEMBER, "the caller is not in this conversation",
            {"conversationId": document},
        )


@dataclass(frozen=True, slots=True)
class _Row:
    created_at_ms: int
    message_id: str
    item: Message | Unknown


def _switch(app: Any) -> ConversationFilesSwitch | None:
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

    switch = _switch(app)
    if (
        switch is None or len(targets) != 1 or params.get("conversationId") or params.get("resourcePaths")
        or block.get("kind") == "recap" or not (_person(source) and _person(targets[0]))
    ):
        return None
    target = targets[0]
    if parse_agent_uri(target) is not None:
        app._refuse_deleting_agent(target)
    with _answers():
        switch.watch()
        try:
            written = switch.conversations.send(source, target, text, operation=operation, reply_to=reply_to)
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

    switch = _switch(app)
    if switch is None:
        return None
    with _answers():
        found = switch.name(app, document, app._consumer_read_keys(participant))
    if found is None:
        return None
    shared, reader = found

    def read(
        *, after: tuple[int, str] | None = None, before: tuple[int, str] | None = None,
        limit: int = 50, newest_first: bool = False,
    ) -> tuple[_Row, ...]:
        start = {"before": before[1]} if before else {"after": after[1] if after else ""}
        if newest_first and not before:
            start = {}
        with _answers():
            try:
                page = switch.conversations.history(reader, shared, limit=limit, **start)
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
    return {
        **entry, "from": item.sender, "to": item.to or item.conversation,
        "intent": "reply" if item.reply_to else "request", "message": item.text,
        **({"editedAtMs": item.edited_at} if item.edited_at is not None else {}),
        **({"bodyOmitted": "recalled"} if item.recalled else {}),
    }


def edit_in_file(app: Any, author: str, document: str, message_id: str, text: str) -> JsonObject | None:
    """The answer of ``conversations.block.edit`` for a message in a file.

    The request carries no key, so every call is an operation of its own.
    """

    switch = _switch(app)
    if switch is None:
        return None
    with _answers():
        try:
            switch.conversations.find(author, message_id)
        except NotFound:
            return None
        try:
            switch.conversations.edit(author, message_id, text, operation=str(uuid4()))
        except NotAllowed as error:
            raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, str(error)) from error
        message = switch.conversations.find(author, message_id).message
    return {
        "conversationId": document, "blockId": message.id, "kind": "message",
        "message": message.text, "editedAtMs": message.edited_at,
    }


def pending_from_files(app: Any, reader: str) -> list[JsonObject]:
    """Rows of ``message.pending.list`` for what the reader has not processed."""

    switch = _switch(app)
    if switch is None:
        return []
    with _answers():
        waiting = switch.conversations.updates(reader)
    return [_consumer_row(update.message, reader, deliveryId=update.message.id, kind="message") for update in waiting]


def body_from_file(app: Any, reader: str, message_id: str) -> JsonObject | None:
    """The answer of ``message.read_body`` for a message in a file."""

    switch = _switch(app)
    if switch is None:
        return None
    with _answers():
        try:
            message = switch.conversations.find(reader, message_id).message
        except (NotAllowed, NotFound):
            return None
        pending = message.id in _waiting(switch, reader, message)
    row = _consumer_row(message, reader)
    return {"ok": True, **row, "message": message.text, "pending": pending, "fetched": True}


def ack_in_file(app: Any, reader: str, message_id: str) -> JsonObject | None:
    """The answer of ``message.ack`` for a message in a file."""

    switch = _switch(app)
    if switch is None:
        return None
    with _answers():
        try:
            message = switch.conversations.find(reader, message_id).message
        except (NotAllowed, NotFound):
            return None
        waiting = _waiting(switch, reader, message)
        if message.id in waiting and next(iter(waiting)) == message.id:
            switch.conversations.done(reader, waiting[message.id], operation=f"ack:{message.id}")
            return {"ok": True, "messageId": message_id, "acknowledged": True}
    code = ipc_errors.MESSAGE_ACK_UNAVAILABLE if message.id in waiting else "MESSAGE_ALREADY_SETTLED"
    return {"ok": False, "messageId": message_id, "acknowledged": False, "code": code}


def _waiting(switch: ConversationFilesSwitch, reader: str, message: Message) -> dict[str, str]:
    updates = switch.conversations.updates(reader, message.conversation, limit=500)
    return {update.message.id: update.position for update in updates}


def _consumer_row(message: Message, reader: str, **more: Any) -> JsonObject:
    return {
        "messageId": message.id, "conversationId": message.conversation, "from": message.sender, "to": reader,
        "intent": "reply" if message.reply_to else "request",
        "summary": message.text.strip().partition("\n")[0][:_SUMMARY_CHARS],
        "bodyBytes": len(message.text.encode()), "origin": {}, **more,
    }


def _person(address: str) -> bool:
    return parse_agent_uri(address) is not None or parse_user_uri(address) is not None
