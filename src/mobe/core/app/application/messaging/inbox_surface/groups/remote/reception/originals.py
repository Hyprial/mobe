"""Durable, exact originals visible in the existing user and Agent history.

Admission metadata stays in the local admission store. Only plain text and
the ordinary reply relation are persisted to the conversation record.
"""

import base64
import hashlib
import json

from ....history import conversation_authority
from ....history.records import read_record_cell
from .. import authority
from .wire import conversation


def record(app, user, agent, item, *, reply_to=None):
    recorder = getattr(app, "_conversation_recorder", None)
    if not recorder or getattr(app, "_conversation_recorder_closed", False):
        raise PermissionError
    payload = {"message": item["text"], "origin": {"via": "daemon" if reply_to else "operator"}}
    if reply_to:
        payload["replyTo"] = reply_to
    body = authority._plain(payload).encode()
    packet = {
        "user": user, "agent": agent, "from": agent if reply_to else user, "to": user if reply_to else agent,
        "createdAtMs": item["at"], "messageId": item["id"], "conversationId": conversation(user, agent),
        "intent": "reply" if reply_to else "request", "payloadSha256": hashlib.sha256(body).hexdigest(),
        "body": base64.b64encode(body).decode("ascii"),
    }
    cell = recorder.record_direct_original(user, agent, packet)
    return dict(cell=cell, id=item["id"], at=item["at"], digest=packet["payloadSha256"])


def verify(app, user, agent, records):
    """Reopen original packets. A copied, edited, incomplete or interrupted reply cannot be confirmed."""
    cell = records[0]["cell"]
    read = read_record_cell(app, cell, authority=conversation_authority(app))
    if read.pending:
        raise PermissionError
    expected = {item["id"]: item for item in records}
    if len(expected) != len(records) or any(item["cell"] != cell for item in records):
        raise PermissionError
    seen = set()
    texts = []
    for row in sorted(read.entries, key=lambda entry: entry.created_at_ms):
        if row.message_id not in expected:
            if row.created_at_ms >= records[0]["at"]:
                raise PermissionError
            continue
        item = expected[row.message_id]
        if (row.message_id in seen or row.redacted or row.message_id in read.overlays.edits
                or row.created_at_ms != item["at"] or row.cell_id != cell or row.body_omitted is not None
                or row.conversation_id != conversation(user, agent) or row.payload_sha256 != item["digest"]
                or hashlib.sha256(row.body).hexdigest() != item["digest"] or row.message_id != records[len(seen)]["id"]
                or (row.sender, row.recipient) != ((agent, user) if len(seen) % 2 else (user, agent))):
            raise PermissionError
        texts.append(json.loads(row.body)["message"])
        seen.add(row.message_id)
    if seen != expected.keys():
        raise PermissionError
    return texts
