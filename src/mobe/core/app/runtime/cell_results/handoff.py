"""Explicit, durable handoff between the members of one cell.

A headless worker hands its work on by finishing a turn, and that hop lives in
bridge memory.  A member in a terminal has no turn result the daemon can read,
so it names the label and the text itself and the daemon writes the next
member's own inbox row.  No request reaches this module yet and none is declared.

Decision notes:

- The request that will call this module gives its own name as ``method``.  The
  name belongs to the request declaration, so it is not repeated here.
- The routing rule is the one the headless hop uses.  This module asks
  ``explicit_handoff`` on the app's cell delivery port and never reads the cell
  actor or builds an envelope.
- One inbox entry, ``hand_on``, closes the caller's row and stores the next one in
  one transaction.  There is no state in between, so nothing has to be finished
  later and nothing is kept in memory.  Of two calls at once one writes.
- A repeat never writes and is never routed again.  When the caller's row is
  closed or gone, the stored next row alone answers.  It must be this node's own
  by id, key and origin stamp, still have its body, and name the caller as the
  member that handed it on.  Same content is a success, other content is refused.
  Once the body was dropped nobody is answered.
- If the inbox's own answer is lost after it wrote, the same call can be repeated
  and reads the result.
- The cell is asked for the entry and the route before the transaction.  If the
  cell changes in between, the hop is the one the old cell allowed, as if the call
  had come a moment earlier.  That is safe because the caller did hold the row
  when it was asked, the inbox still requires that row to be open, and the new
  entry finds it closed and gets the normal refusal.  The next member can be one
  that has just left the cell; the read gate then shows it nothing.
- The next row's id is derived from the caller's row id, so one row has at most
  one successor.  An id that was used before in any way is refused.
- Who holds the work is read from the inbox.  A row that was handed on belongs to
  the member it is addressed to.  Any other row belongs to the cell's entry, at
  the entry's own address or at the agent's, where sends and group rows are
  stored.  Every other case gets one refusal that does not say which check
  failed.
- The agent's own address can stand for a member named by that address or by the
  agent's name.  Both names are offered and the cell's member list decides.
- A handed row is recognised by its derived id, its key and this node's own
  origin stamp together, so a payload field alone never makes a caller holder.
- The next member must have a running terminal row.  A headless non-entry member
  is not dispatched from its own address, so its row would wait for ever.  Its
  address must also be claimed; the inbox entry checks that and refuses without a
  notice to the original sender.  A dormant member is therefore refused.
- Work whose id has the workflow prefix is refused.  The headless path settles
  workflow work before any hop.  The prefix is wider than the workflow store's
  own record, which errs on the side of refusing.
- The successor keeps the sender, conversation, intent, deadline and envelope of
  the caller's row, as the headless hop does.  In a group conversation it also
  keeps the fields that tie a row to its group message.
- Because the sender is kept, the handed text also appears in the sender's own
  conversation as if the sender had written it.  That must be solved before
  agents can reach this module.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from mobe.core.domain.messaging.interface import InboxMessage, summary_from_text
from mobe.kernel import (
    DaemonRequestError,
    ipc_errors,
    is_group_id_segment,
    member_actor_parts,
    member_actor_uri,
    parse_agent_uri,
)

HANDOFF_FIELD = "cellHandoff"

NOT_CURRENT_HOP = "not_current_hop"
NO_NEXT_MEMBER = "no_next_member"
CELL_NOT_READY = "cell_not_ready"
CELL_RETIRED_REASON = "cell_retired"
ALREADY_HANDED_OFF = "already_handed_off"
NEXT_MEMBER_UNAVAILABLE = "next_member_unavailable"
WORKFLOW_WORK = "workflow_work"
INVALID_REQUEST = "invalid_request"

_WORKFLOW_ID_PREFIX = "workflow-"
_KEY_PREFIX = "cell-handoff:"
_GROUP_FIELDS = ("groupMessageId", "mentions", "replyTo")
_ACTION_REASONS = {
    "done": NO_NEXT_MEMBER,
    "pending": CELL_NOT_READY,
    "retired": CELL_RETIRED_REASON,
    "not_holder": NOT_CURRENT_HOP,
}


@dataclass(frozen=True, slots=True)
class CellHandoff:
    """What a handed row records about the hop that created it."""

    source_message_id: str
    root_message_id: str
    hop_index: int
    label: str
    holder: str


@dataclass(frozen=True, slots=True)
class CellMemberRef:
    """One daemon-minted agent address and the member names it can stand for."""

    agent: Any
    names: tuple[str, ...]


def handoff_message_id(source_message_id: str) -> str:
    """The one id the successor of ``source_message_id`` can have."""

    return str(uuid5(NAMESPACE_URL, f"mobe:cell-handoff:{source_message_id}"))


def _body(row: InboxMessage) -> dict[str, Any]:
    try:
        body = json.loads(row.payload)
    except (ValueError, RecursionError):
        return {}
    return body if isinstance(body, dict) else {}


def _written_here(row: InboxMessage, source_message_id: str, node_id: str) -> bool:
    return (
        row.origin_node == node_id
        and row.message_id == handoff_message_id(source_message_id)
        and row.idempotency_key == f"{_KEY_PREFIX}{source_message_id}"
    )


def handoff_of(row: InboxMessage, node_id: str) -> CellHandoff | None:
    """The handoff this node recorded in ``row``, or None for any other row."""

    record = _body(row).get(HANDOFF_FIELD)
    if not isinstance(record, dict):
        return None
    source = record.get("sourceMessageId")
    root = record.get("rootMessageId")
    hop = record.get("hop")
    label = record.get("label")
    holder = record.get("holder")
    if (
        not isinstance(source, str)
        or not isinstance(root, str)
        or not isinstance(label, str)
        or not isinstance(holder, str)
        or type(hop) is not int
        or hop < 1
    ):
        return None
    if not _written_here(row, source, node_id):
        return None
    return CellHandoff(source, root, hop, label, holder)


def _member_address(app: Any, agent: Any, member: str) -> str:
    if member == str(agent.uri):
        return member
    return app._agent_address(member_actor_uri(agent.actor, member), agent.owner)


def member_ref(app: Any, actor: str) -> CellMemberRef | None:
    """Resolve an authenticated address to its agent and its member names.

    The agent's own member is named by the agent URI or by the agent's name;
    every other member by the token in ``name@member``.  The address is minted
    again and compared, so only a spelling the daemon itself produces is accepted.
    """

    address = parse_agent_uri(actor)
    if address is None:
        return None
    parts = member_actor_parts(address[2])
    for agent in app.agents.list():
        if parts is None:
            if str(agent.uri) == actor:
                return CellMemberRef(agent, (actor, str(agent.actor)))
        elif _member_address(app, agent, parts[1]) == actor:
            return CellMemberRef(agent, (parts[1],))
    return None


def handed_member(app: Any, actor: str) -> tuple[str, tuple[str, ...]] | None:
    """The (agent address, member names) of an actor that holds handed work now."""

    inbox = getattr(app, "_inbox", None)
    if inbox is None:
        return None
    ref = member_ref(app, actor)
    if ref is None:
        return None
    if any(handoff_of(row, app.node_id) for row in inbox.pending_messages(actor)):
        return str(ref.agent.uri), ref.names
    return None


def _refuse(reason: str, message: str) -> DaemonRequestError:
    return DaemonRequestError(ipc_errors.INVALID_ARGUMENT, message, {"reason": reason})


def _text(params: Mapping[str, Any], name: str) -> str:
    value = params.get(name)
    if not isinstance(value, str) or not value.strip():
        raise _refuse(INVALID_REQUEST, f"{name} must be a non-empty string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _refuse(INVALID_REQUEST, f"{name} must be valid UTF-8 text") from None
    return value


def _successor(
    app: Any,
    source: InboxMessage,
    *,
    recipient: str,
    text: str,
    record: CellHandoff,
) -> InboxMessage:
    body: dict[str, Any] = {"message": text}
    stored = _body(source)
    origin = stored.get("origin")
    if isinstance(origin, dict) and origin:
        body["origin"] = origin
    if is_group_id_segment(source.conversation_id):
        body.update({key: stored[key] for key in _GROUP_FIELDS if key in stored})
    body[HANDOFF_FIELD] = {
        "sourceMessageId": record.source_message_id,
        "rootMessageId": record.root_message_id,
        "hop": record.hop_index,
        "label": record.label,
        "holder": record.holder,
    }
    return replace(
        source,
        message_id=handoff_message_id(source.message_id),
        recipient=recipient,
        payload=json.dumps(body, separators=(",", ":")).encode(),
        created_at_ms=time.time_ns() // 1_000_000,
        idempotency_key=f"{_KEY_PREFIX}{source.message_id}",
        origin_node=app.node_id,
        summary=summary_from_text(text),
    )


def _is_open(app: Any, source: InboxMessage) -> bool:
    return any(
        row.message_id == source.message_id
        for row in app._inbox.pending_messages(source.recipient)
    )


def _answer(
    message_id: str, recipient: str, hop_index: int, *, duplicate: bool
) -> dict[str, Any]:
    return {
        "ok": True,
        "messageId": message_id,
        "handoffId": handoff_message_id(message_id),
        "to": recipient,
        "hop": hop_index,
        "duplicate": duplicate,
    }


def _earlier_answer(
    app: Any, message_id: str, *, caller: str, label: str, text: str
) -> dict[str, Any]:
    """Answer a call for a closed row from the stored next row; writes nothing."""

    stored = app._inbox.harness_failure_original(handoff_message_id(message_id))
    record = handoff_of(stored, app.node_id) if stored is not None else None
    if record is None or record.holder != caller:
        raise _not_holder()
    if record.label != label or _body(stored).get("message") != text:
        raise _refuse(
            ALREADY_HANDED_OFF, "this message was already handed on with other content"
        )
    return _answer(message_id, stored.recipient, record.hop_index, duplicate=True)


def _not_holder() -> DaemonRequestError:
    return _refuse(
        NOT_CURRENT_HOP, "the caller does not hold this message as the cell's current member"
    )


def hand_off_cell_work(
    app: Any,
    params: Mapping[str, Any],
    trusted_message_origin: str | None = None,
    *,
    method: str,
) -> dict[str, Any]:
    """Hand the caller's current work to the next member of its cell."""

    if "sessionRef" not in params:
        raise DaemonRequestError(
            ipc_errors.STALE_SESSION, "a cell handoff needs the member's own session"
        )
    caller = app._authenticated_message_caller(
        params, method=method, trusted_origin=trusted_message_origin
    ).subject
    message_id = _text(params, "messageId")
    label = _text(params, "label")
    text = _text(params, "message")
    source = app._inbox.harness_failure_original(message_id)
    if source is None or not _is_open(app, source):
        return _earlier_answer(app, message_id, caller=caller, label=label, text=text)
    decide = getattr(app._cell_delivery, "explicit_handoff", None)
    if not callable(decide):
        raise _refuse(CELL_NOT_READY, "the cell is not ready to route work")
    ref = member_ref(app, caller)
    if ref is None:
        raise _not_holder()
    agent_address = str(ref.agent.uri)
    held = handoff_of(source, app.node_id)
    if source.recipient != caller and (held is not None or source.recipient != agent_address):
        raise _not_holder()
    chosen = decide(
        agent_address,
        members=ref.names,
        label=label,
        hop_index=held.hop_index if held is not None else 0,
    )
    if chosen.action != "hop" or chosen.member is None:
        reason = _ACTION_REASONS.get(chosen.action, CELL_NOT_READY)
        raise _refuse(reason, f"the cell cannot route this handoff: {reason}")
    root = held.root_message_id if held is not None else source.message_id
    if root.startswith(_WORKFLOW_ID_PREFIX):
        raise _refuse(WORKFLOW_WORK, "workflow work is answered, not handed on")
    unavailable = _refuse(
        NEXT_MEMBER_UNAVAILABLE, "the next member cannot receive work now; try again later"
    )
    try:
        recipient = _member_address(app, ref.agent, chosen.member)
    except ValueError:
        raise unavailable from None
    if recipient not in app._interactive_member_actors():
        raise unavailable
    result = app._inbox.hand_on(
        source,
        _successor(
            app,
            source,
            recipient=recipient,
            text=text,
            record=CellHandoff(message_id, root, chosen.hop_index, label, caller),
        ),
    )
    if result.accepted:
        app._queue_agent_activity(caller)
        return _answer(message_id, recipient, chosen.hop_index, duplicate=False)
    if result.duplicate:
        raise _not_holder()
    if result.code == ipc_errors.MESSAGE_ACK_UNAVAILABLE:
        return _earlier_answer(app, message_id, caller=caller, label=label, text=text)
    raise unavailable


__all__ = [
    "CellHandoff",
    "CellMemberRef",
    "HANDOFF_FIELD",
    "hand_off_cell_work",
    "handed_member",
    "handoff_message_id",
    "handoff_of",
    "member_ref",
]
