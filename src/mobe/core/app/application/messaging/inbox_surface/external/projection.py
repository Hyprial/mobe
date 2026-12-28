"""Read the same live delivery as message.read_body, without taking custody.

Only a daemon-resolved ordinary Agent is a viewer. A group delivery is
a pointer, never authority to retain a previous admission or older text.
"""

from __future__ import annotations

from hashlib import sha256

from mobe.core.domain.messaging.interface import message_class_of
from mobe.kernel import DaemonRequestError, MessageClass, is_agent_id_segment, is_group_id_segment, parse_agent_uri

from ..groups.delivery import _local_agent, group_row_id
from ..groups.history import interaction_content
from ..groups.members import member_id_of
from ..groups.messages import _replied, _row_group_message
from ..groups.requests import _member_read

PAGE_SIZE = 50


class MemberInbox:
    def __init__(self, app, address: str, session_ref: str):
        parsed = parse_agent_uri(address)
        if parsed is None or not is_agent_id_segment(parsed[2]):
            raise PermissionError("Missing member")
        agent = _local_agent(app, parsed[2])
        if agent is None or agent.uri != address or member_id_of(app, address) != parsed[2]:
            raise PermissionError("Missing member")
        self.session_ref = session_ref
        self.app = app
        self.address = address
        self.viewer = parsed[2]

    def _group(self, row):
        post = _row_group_message(row)
        group = row.conversation_id
        if not post or row.message_id != group_row_id(group, post, self.viewer):
            return None
        try:
            read, state, member = _member_read(self.app, group, self.viewer, complete=True)
        except DaemonRequestError:
            return None
        entry = _replied(read.for_member(self.viewer).entries, post)
        if (not entry or not entry.mention_joins or entry.body_omitted
                or member.address != self.address or member.joined_at_ms > entry.created_at_ms
                or len(entry.mentions) != len(entry.mention_joins)):
            return None
        joins = dict(zip(entry.mentions, entry.mention_joins, strict=True))
        if not joins.get(self.viewer) or joins[self.viewer] != dict(state.join_ids).get(self.viewer):
            return None
        content = interaction_content(entry, read.overlays)
        if content.get("bodyOmitted"):
            return None
        return {"groupMessageId": post, "message": content["message"], "kind": "mention"}

    def project(self, row):
        if (row.recipient != self.address or row.intent not in {"request", "reply"}
                or message_class_of(row) != MessageClass.INTERACTION):
            return None
        if is_group_id_segment(row.conversation_id):
            data = self._group(row)
            if not data:
                return None
        else:
            if _row_group_message(row):
                return None
            visible = self.app._read_body_row(row, pending=True, fetched=False)
            data = {"kind": "direct", "message": visible["message"]}
        return {
            "deliveryId": row.message_id, "conversationId": row.conversation_id,
            "to": self.address, "from": row.sender, "intent": row.intent, "untrusted": True, **data,
        }

    def _read(self, render):
        def visible(actor, pending):
            if actor != self.address:
                raise PermissionError("Wrong recipient")
            return render(pending)

        return self.app.list_pending_messages(
            "message.pending.list", {"actor": self.address, "sessionRef": self.session_ref}, "worker",
            member_projection=visible,
        )

    def preview(self, delivery_id: str):
        def find(rows):
            for row in rows:
                if row.message_id == delivery_id:
                    projected = self.project(row)
                    if projected:
                        return projected
                    break
            raise PermissionError("Delivery unavailable")

        return self._read(find)

    def _cursor(self, delivery_id):
        return sha256(f"{self.address}\0{delivery_id}".encode()).hexdigest()

    def page(self, cursor: str | None = None):
        return self._read(lambda rows: self._page(rows, cursor))

    def _page(self, rows, cursor):
        items = []
        for row in rows:
            if cursor is not None and cursor != self._cursor(row.message_id):
                continue
            shown = self.project(row)
            if shown is None:
                continue
            if cursor is not None:
                cursor = None
            elif len(items) == PAGE_SIZE:
                return {"deliveries": items, "cursor": self._cursor(items[-1]["deliveryId"])}
            else:
                items.append({name: shown[name] for name in (
                    "deliveryId", "conversationId", "to", "kind", "groupMessageId",
                ) if name in shown})
        if cursor is not None:
            raise PermissionError("Restart from first page")
        return {"deliveries": items, "cursor": None}
