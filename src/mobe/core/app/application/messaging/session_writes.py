"""Daemon-owned conversation access for post-turn session plugins."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from mobe.core.app.session_plugins import (
    ConversationBlockPort,
    SessionBlock,
    SessionBlockPermissionError,
    SessionPluginTransientError,
    TurnCompletion,
    VisibleMessage,
    require_active_turn,
)
from mobe.core.domain.messaging.interface import conversation_cell_id, recap_input_allowed, stable_agent_block_id, summary_from_text
from mobe.kernel import is_group_id_segment, parse_agent_uri

from .inbox_surface.blocks import (
    edit_own_block_as_agent,
    mark_session_block,
    principal_for_address,
    read_overlays,
)
from .inbox_surface.groups import get_group
from .inbox_surface.history import conversation_authority


class _SessionWrites:
    def __init__(self, app: Any) -> None:
        self.app = app

    def _principal(self, actor: str) -> str:
        if parse_agent_uri(actor) is None:
            raise SessionBlockPermissionError("a session writer must be an agent")
        record = self.app.agents.get(actor)
        if record is None or str(record.uri) != actor:
            raise SessionBlockPermissionError("agent no longer registered")
        return principal_for_address(self.app, actor) or actor

    def _direct(self, actor: str, conversation_id: str) -> Any:
        heads, available = self.app._listed_heads(actor)
        if not available:
            raise SessionPluginTransientError("direct conversation is unavailable")
        for head in heads:
            if head.conversation_id == conversation_id:
                return head
        raise SessionBlockPermissionError("conversation is not available to this agent")

    def resolve(self, *, agent_id: str, sender: str, legacy_conversation_id: str) -> str | None:
        if is_group_id_segment(legacy_conversation_id):
            return legacy_conversation_id
        if not sender:
            return None
        stamp = self.app._conversation_stamp(agent_id, sender)
        if not stamp:
            return None
        return conversation_cell_id(conversation_authority(self.app), stamp, legacy_conversation_id)

    def _history(self, actor: str, conversation_id: str) -> Iterator[dict[str, Any]]:
        self._principal(actor)
        params = {"from": actor, "conversationId": conversation_id, "limit": 100}
        while True:
            page = self.app._ipc_conversations_history("conversations.history", params, "daemon")
            if page["pageCompleteness"] != "complete":
                raise SessionPluginTransientError("conversation is incomplete")
            yield from page["entries"]
            cursor = page.get("nextCursor")
            if not cursor:
                return
            params["cursor"] = cursor

    def _source(self, turn: TurnCompletion) -> tuple[str, str, set[str]]:
        require_active_turn(turn)
        actor, cid = turn.agent_id, turn.conversation_id
        if is_group_id_segment(cid):
            detail = get_group(self.app, {"from": actor, "conversationId": cid}, trusted_origin="daemon")
            return detail["self"], cid, {m["memberId"] for m in detail["members"]}
        head = self._direct(actor, cid)
        return actor, head.legacy_conversation_id, {actor, head.peer}

    def is_private_conversation(self, turn: TurnCompletion) -> bool:
        self._principal(turn.agent_id)
        reader, source, members = self._source(turn)
        return not source or reader not in members

    def visible(self, *, binding: TurnCompletion,
                after_cursor: str | None = None) -> list[VisibleMessage]:
        require_active_turn(binding)
        agent_id, conversation_id = binding.agent_id, binding.conversation_id
        reader, source, members = self._source(binding)
        overlays = read_overlays(self.app, conversation_id)
        messages = []
        for item in self._history(agent_id, conversation_id):
            mid = item.get("messageId")
            edit = overlays.edits.get(mid)
            if not recap_input_allowed(
                item, source=source, reader=reader, members=members,
                plugin_written=mid in overlays.initial or bool(edit and edit.plugin_name),
            ):
                continue
            row = VisibleMessage(
                block_id=mid, author=item["from"], body=item["message"],
                created_at_ms=item["createdAtMs"], private=False,
            )
            if after_cursor is None or row.effective_cursor > after_cursor:
                messages.append(row)
        return messages

    def read_own_block(self, binding: TurnCompletion, plugin_name: str) -> SessionBlock | None:
        """A confirmed post can predate its coverage write. Revisit it from the start."""
        require_active_turn(binding)
        actor, cid = binding.agent_id, binding.conversation_id
        author = self._principal(actor)
        bid = stable_agent_block_id(cid, author, plugin_name)
        item = next((row for row in self._history(actor, cid) if row.get("blockId") == bid), None)
        if item is None:
            return None
        coverage = read_overlays(self.app, cid).coverage(bid, author)
        if item.get("author") not in (author, actor) or item.get("bodyOmitted"):
            raise SessionBlockPermissionError("not this plugin's authored block")
        if coverage is not None and coverage.plugin_name != plugin_name:
            raise SessionBlockPermissionError("block belongs to another plugin")
        cursor = coverage.covered_cursor if coverage else None
        return SessionBlock(
            bid, cid, item["kind"], actor, item["message"], tuple(item.get("tags", ())),
            item["createdAtMs"], item.get("editedAtMs"), cursor, plugin_name,
        )

    def write(self, *, binding: TurnCompletion, kind: str, body: str,
              tags: tuple[str, ...], idempotency_key: str, covered_cursor: str | None,
              plugin_name: str) -> SessionBlock:
        require_active_turn(binding)
        agent_id, conversation_id = binding.agent_id, binding.conversation_id
        author = self._principal(agent_id)
        block_id = stable_agent_block_id(conversation_id, author, plugin_name)
        params = {
            "from": agent_id, "message": body, "kind": kind, "tags": list(tags),
            "summary": summary_from_text(body), "idempotencyKey": block_id,
            "conversationId": conversation_id,
        }
        if not is_group_id_segment(conversation_id):
            head = self._direct(agent_id, conversation_id)
            self.app._enforce_send_to(self.app._visibility_identity(agent_id), (head.peer,))
            params.update(to=[head.peer], conversationId=head.legacy_conversation_id)
        result = self.app._ipc_message_send("message.send", params, "daemon", recorded_message_id=block_id)
        if result["messageId"] != block_id:
            raise SessionPluginTransientError("post did not retain the plugin block id")
        mark_session_block(
            self.app, binding=binding, block_id=block_id, kind=kind, plugin_name=plugin_name,
            covered_cursor=covered_cursor,
        )
        return SessionBlock(
            block_id, conversation_id, kind, agent_id, body, tags,
            covered_cursor=covered_cursor, plugin_name=plugin_name,
        )

    def edit(self, *, binding: TurnCompletion, block_id: str, body: str,
             tags: tuple[str, ...], idempotency_key: str, covered_cursor: str | None,
             plugin_name: str) -> SessionBlock:
        require_active_turn(binding)
        agent_id, conversation_id = binding.agent_id, binding.conversation_id
        author = self._principal(agent_id)
        if block_id != stable_agent_block_id(conversation_id, author, plugin_name):
            raise SessionBlockPermissionError("a plugin can edit only its own block")
        result = edit_own_block_as_agent(
            self.app, binding=binding, block_id=block_id,
            message=body, tags=tags, plugin_name=plugin_name, covered_cursor=covered_cursor,
        )
        return SessionBlock(
            block_id, conversation_id, result["kind"], agent_id, body, tags,
            edited_at_ms=result["editedAtMs"], covered_cursor=covered_cursor, plugin_name=plugin_name,
        )


def conversation_port(app: Any) -> ConversationBlockPort:
    writer = _SessionWrites(app)
    return ConversationBlockPort(
        read_visible_messages=writer.visible, read_own_block=writer.read_own_block,
        write_block=writer.write, edit_own_block=writer.edit,
        resolve_conversation_id=writer.resolve, is_private_conversation=writer.is_private_conversation,
    )
