"""Send-boundary receipts, stamps and the reply-association check (T1b).

Decision notes (CM-PLAN.md「T1b 摘掉调用」, owner rulings 2026-11-19 and
2026-11-20):

- This module is what remains of ``inbox_surface/link_send.py`` after the
  send-link gate was removed: nothing here asks a ``LinkGate``.  Kept
  pieces: the durable replay receipt read that makes an idempotent retry
  of one operation return its original outcome, the ``replyTo`` parameter
  validation the wire golden corpus pins (WG-036), the conversation
  attribution stamp every outbound row still carries (the ``t.``/``p.``
  key derivation is the pure ``conversations.direct_key``),
  and ``_thread_bind``, which keeps recording thread endpoints until the
  ``threads.*`` surface is removed (T2b).
- The reply-association checks (Δ2) survive without any link service: a
  ``replyTo`` that names no open request for the sender is
  ``MESSAGE_REPLY_UNAVAILABLE``; one that names another sender's request
  is ``INVALID_ARGUMENT``; a row that is itself a reply does not count.
  Text and data shapes are the ones ``links/service/gate.py`` used, so
  callers cannot tell the check moved.  Scope is unchanged too: internal
  actors and non-agent senders are not checked.
- A key that already sent one content cannot send another (#2762).  The
  receipt is found by message id alone, so ``_replay_delivery`` also asks the
  stored copy whether the content differs and refuses with the code the
  direct user path uses.  An honest repeat and a send with nothing left to
  compare answer the first result, under the conversation it was stored in.
- A database that cannot be read is ``DAEMON_UNAVAILABLE``, for the comparison
  and, when the caller gave the key or the message id, for the receipt: going
  on would claim a success nobody checked.  Repeating the call with the same
  key is safe, since the key still names one message.  A send without a
  caller's key, also one keyed by its request id, still goes on when its
  receipt cannot be read: the same request id means the same request.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from mobe.kernel import (
    RESERVED_AGENT_ACTOR_NAMES,
    DaemonRequestError,
    ipc_errors,
    parse_agent_uri,
    uri_scheme,
)
from mobe.core.edge.api.ipc.params import JsonObject


def _payload_reply_to(payload: bytes) -> str | None:
    """The explicit request id a reply carries inside its payload, if any."""

    try:
        body = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(body, dict):
        return None
    value = body.get("replyTo")
    return value if isinstance(value, str) else None


def _is_governed_agent_pair(sender: str, target: str) -> bool:
    if sender == target:
        return False
    parsed_sender = parse_agent_uri(sender)
    parsed_target = parse_agent_uri(target)
    if parsed_sender is None or parsed_target is None:
        return False
    return (
        parsed_sender[2] not in RESERVED_AGENT_ACTOR_NAMES
        and parsed_target[2] not in RESERVED_AGENT_ACTOR_NAMES
    )


class _SendReceiptsMixin:
    """Send-boundary receipt and stamp glue for the ``DaemonApplication`` cluster."""

    def _conversation_stamp(self, sender: str, recipient: str) -> str | None:
        """The ``t.`` id of the conversation one message travels on, or None."""

        from mobe.core.domain.messaging.conversations import direct_key

        try:
            key = direct_key(sender, recipient)
        except Exception:  # noqa: BLE001 - an unstamped row is still delivered
            return None
        return None if key is None else key.id

    @staticmethod
    def _link_reply_to_param(value: object) -> str | None:
        """Ruling 39: ``replyTo`` is a non-empty string or absent, never ``""``."""

        if value is None:
            return None
        if not isinstance(value, str) or not value:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "replyTo must be a non-empty string",
            )
        return value

    def _compare_send(self, message_id: str, content: JsonObject) -> tuple[bool, str | None]:
        try:
            return self._inbox.compare_send(message_id, **content)
        except sqlite3.Error as error:
            raise self._unread_send(message_id, error) from error

    def _unread_send(self, message_id: str, error: sqlite3.Error) -> ipc_errors.DaemonUnavailableError:
        self._log("warn", "daemon", "send.replay_read_failed",
                  messageId=message_id, error=type(error).__name__)
        return ipc_errors.DaemonUnavailableError(
            "the record of earlier sends could not be read, so it is unknown whether this "
            "content was sent before; repeat the same call with the same idempotencyKey",
        )

    def _replay_delivery(
        self, message_id: str, *, target: str, content: JsonObject, keyed: bool
    ) -> dict[str, Any] | None:
        """The durable receipt of an earlier identical send, or None (B6).

        The message id is derived from the operation id, so a replayed send
        reaches the same id.  A receipt short-circuits the whole boundary: no
        second delivery attempt.  Other *content* under that id is refused.  An
        unreadable receipt never blocks a send without a caller's key; a *keyed*
        one is refused as retryable before anything is submitted.
        """

        reader = getattr(self._inbox, "submission_result_for_message", None)
        if not callable(reader):
            return None
        try:
            receipt = reader(message_id)
        except Exception as error:  # noqa: BLE001 - a replay read never blocks a send without a key
            if not keyed:
                return None
            if isinstance(error, sqlite3.Error):
                raise self._unread_send(message_id, error) from error
            raise
        if receipt is None:
            return None
        differs, stored_in = self._compare_send(message_id, content)
        if differs:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                f"idempotencyKey already sent different content to {target!r}; "
                "the new content was not sent",
                {"target": target, "messageId": message_id},
            )
        fields: dict[str, Any] = {
            "target": target,
            "messageId": message_id,
            "accepted": bool(receipt.accepted),
            "queued": bool(receipt.queued),
            **({"conversationId": stored_in} if stored_in else {}),
        }
        if receipt.code:
            fields["code"] = receipt.code
        return fields

    def _validate_reply_association(
        self,
        params: JsonObject,
        *,
        source: str,
        target: str,
        reply_to: str,
        user_queued: bool,
    ) -> None:
        """Δ2: the reply association must name an open request of this sender.

        Checked where the link gate used to be asked (a managed agent
        target, or this node's queued ``user:`` target) and only for an
        agent sender, exactly the pairs the gate governed.
        """

        if uri_scheme(source) != "agent":
            return
        if not user_queued and not _is_governed_agent_pair(source, target):
            return
        original: Any = None
        for key in self._message_consumer_keys(params, actor=source):
            for row in self._inbox.pending_messages(key):
                if row.message_id == reply_to:
                    original = row
                    break
            if original is not None:
                break
        if original is None or _payload_reply_to(original.payload) is not None:
            raise DaemonRequestError(
                ipc_errors.MESSAGE_REPLY_UNAVAILABLE,
                f"no open request {reply_to!r} to reply to",
            )
        if uri_scheme(target) != "route" and original.sender != target:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                f"request {reply_to!r} came from {original.sender!r}, "
                f"not {target!r}",
            )
