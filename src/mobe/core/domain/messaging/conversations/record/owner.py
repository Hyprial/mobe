"""Recover a verified owner's Agent conversation without generating a delivery."""

from __future__ import annotations

import base64
import hashlib
import json

from mobe.core.domain.messaging.conversations.keys import direct_key
from mobe.core.domain.messaging.conversations.record.contracts import (
    RecordEntry, conversation_cell_id, entry_key,
)
from mobe.core.domain.messaging.conversations.record.kinds import (
    EDIT_KEY_PREFIX, PUBLISH_KEY_PREFIX, PUBLISH_RIGHT_KEY_PREFIX,
)
from mobe.kernel import (
    MessageClass, canonical_agent_uri, canonical_user_uri, is_agent_id_segment,
    is_group_id_segment, is_user_id_segment, parse_agent_uri, parse_user_uri,
)

_FIELDS = {
    "agent", "user", "from", "to", "intent", "createdAtMs", "conversationId",
    "messageId", "payloadSha256", "body",
}
OWNER_HISTORY_SOURCE = "owner-history"
_MAX_BODY = 384 * 1024


def _require(ok):
    if not ok:
        raise ValueError("invalid owner history entry")


def _name(value):
    return isinstance(value, str) and 0 < len(value) <= 1024 and value.isprintable() and not value.isspace()


def _message(body, *, by_agent, intent):
    payload = json.loads(body)
    _require(isinstance(payload, dict) and set(payload) <= {"message", "origin", "topic", "replyTo"})
    _require(isinstance(payload.get("message"), str) and payload["message"])
    _require(payload.get("topic") is None or isinstance(payload["topic"], str))
    via = ("session", "daemon") if by_agent else ("operator",)
    _require(any(payload.get("origin") == {"via": source} for source in via))
    _require((intent == "request" and "replyTo" not in payload)
             or (intent == "reply" and _name(payload.get("replyTo"))))


def restore_entry(authority, user, agent, wire) -> RecordEntry:
    """Derive local attribution from the endpoints. Never accept a peer's storage reference."""
    _require(isinstance(wire, dict) and set(wire) == _FIELDS)
    _require(wire["user"] == user and wire["agent"] == agent and _name(agent) and _name(user))
    address, uid = parse_agent_uri(agent), parse_user_uri(user)
    _require(address and is_agent_id_segment(address[2]) and canonical_agent_uri(*address) == agent)
    _require(uid and is_user_id_segment(uid) and canonical_user_uri(uid) == user)
    sender, recipient = wire["from"], wire["to"]
    _require((sender, recipient) in ((agent, user), (user, agent)))
    key = direct_key(sender, recipient)
    _require(key is not None and key.kind == "user")
    mid, cid, created = wire["messageId"], wire["conversationId"], wire["createdAtMs"]
    _require(_name(mid) and not mid.startswith((EDIT_KEY_PREFIX, PUBLISH_KEY_PREFIX, PUBLISH_RIGHT_KEY_PREFIX)))
    _require(_name(cid) and not is_group_id_segment(cid) and type(created) is int and 0 < created < 2**53)
    _require(isinstance(wire["body"], str) and len(wire["body"]) <= _MAX_BODY * 4 // 3)
    body = base64.b64decode(wire["body"], validate=True)
    sha = hashlib.sha256(body).hexdigest()
    _require(sha == wire["payloadSha256"] and base64.b64encode(body).decode("ascii") == wire["body"])
    _message(body, by_agent=sender == agent, intent=wire["intent"])
    position = int.from_bytes(hashlib.sha256(mid.encode()).digest()[:6], "big")
    return RecordEntry(
        key=entry_key(OWNER_HISTORY_SOURCE, position, sha), source=OWNER_HISTORY_SOURCE, position=position,
        message_id=mid, conversation_id=cid, thread_id=key.id,
        cell_id=conversation_cell_id(authority, key.id, cid),
        sender=sender, recipient=recipient, intent=wire["intent"], created_at_ms=created,
        recorded_at_ms=created, payload_sha256=sha, body=body,
    )


def export_entry(authority: str, user: str, row: RecordEntry) -> dict | None:
    """Only original interaction rows with intact bodies in the expected private document."""
    if (
        row.redacted or row.body_omitted is not None or row.message_class != MessageClass.INTERACTION
        or user not in (row.sender, row.recipient) or len(row.body) > _MAX_BODY
    ):
        return None
    agent = row.sender if row.recipient == user else row.recipient
    wire = {
        "agent": agent, "user": user, "from": row.sender, "to": row.recipient,
        "messageId": row.message_id, "conversationId": row.conversation_id,
        "intent": row.intent, "createdAtMs": row.created_at_ms,
        "payloadSha256": row.payload_sha256, "body": base64.b64encode(row.body).decode("ascii"),
    }
    try:
        expected = restore_entry(authority, user, agent, wire)
    except (ValueError, TypeError, RecursionError):
        return None
    if expected.cell_id != row.cell_id or expected.thread_id != row.thread_id:
        return None
    return wire
