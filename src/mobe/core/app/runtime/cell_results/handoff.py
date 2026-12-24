"""Explicit, durable handoff between the members of one cell.

A headless worker hands its work on by finishing a turn, and that hop lives in
bridge memory.  A member in a terminal has no turn result the daemon can read,
so it names the label and the text itself and the daemon writes the next
member's own inbox row.  No request reaches this module yet: the method spec is
declared in ``request_catalog/message/handoff`` and is not registered.

Decision notes:

- The routing rule is the one the headless hop uses.  This module asks
  ``explicit_handoff`` on the app's cell delivery port and never reads the cell
  actor or builds an envelope.
- The next row is written first and the caller's row is settled second.  A stop
  between the two leaves the caller's row pending, so the same call can be made
  again; it finds the next row and only settles.  Nothing is kept in memory.
- The next row's id is derived from the caller's row id, so one row has at most
  one successor.  A repeated call answers from the stored successor and is never
  routed again, even after the cell changed.  Another label or text is refused.
- Both writes use entries that already own them: ``_local_delivery.deliver``,
  the way group rows are written, and ``acknowledge_message``.  This module adds
  no raw inbox write.
- Who holds the work is read from the inbox.  The row must be addressed to the
  caller; a row that was handed on belongs to its recipient's member, any other
  row belongs to the cell's entry.  Every other case gets one refusal that does
  not say which check failed.
- A handed row is recognised by its derived id, its key and this node's own
  origin stamp together, so a payload field alone never makes a caller holder.
- The next member must have a running terminal row.  A headless non-entry member
  is not dispatched from its own address, so its row would wait for ever, and an
  unclaimed address would send the original sender a failure notice.
- Work whose id has the workflow prefix is refused.  The headless path settles
  workflow work before any hop.  The prefix is wider than the workflow store's
  own record, which errs on the side of refusing.
- The successor keeps the sender, conversation, intent, deadline and envelope of
  the caller's row, as the headless hop does.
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
    member_actor_parts,
    member_actor_uri,
    parse_agent_uri,
)

HANDOFF_METHOD = "message.handoff"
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


@dataclass(frozen=True, slots=True)
class CellMemberRef:
    """One cell member behind a daemon-minted agent address."""

    agent: Any
    member: str


def handoff_message_id(source_message_id: str) -> str:
    """The one id the successor of ``source_message_id`` can have."""

    return str(uuid5(NAMESPACE_URL, f"mobe:cell-handoff:{source_message_id}"))


def _body(row: InboxMessage) -> dict[str, Any]:
    try:
        body = json.loads(row.payload)
    except (ValueError, RecursionError):
        return {}
    return body if isinstance(body, dict) else {}


def handoff_of(row: InboxMessage, node_id: str) -> CellHandoff | None:
    """The handoff this node recorded in ``row``, or None for any other row."""

    record = _body(row).get(HANDOFF_FIELD)
    if not isinstance(record, dict) or row.origin_node != node_id:
        return None
    source = record.get("sourceMessageId")
    root = record.get("rootMessageId")
    hop = record.get("hop")
    label = record.get("label")
    if (
        not isinstance(source, str)
        or not isinstance(root, str)
        or not isinstance(label, str)
        or type(hop) is not int
        or hop < 1
    ):
        return None
    if row.message_id != handoff_message_id(source):
        return None
    if row.idempotency_key != f"{_KEY_PREFIX}{source}":
        return None
    return CellHandoff(source, root, hop, label)


def _member_address(app: Any, agent: Any, member: str) -> str:
    if member == str(agent.uri):
        return member
    return app._agent_address(member_actor_uri(agent.actor, member), agent.owner)


def member_ref(app: Any, actor: str) -> CellMemberRef | None:
    """Resolve an authenticated address to its agent and its member name.

    The agent's own member is named by the agent URI; every other member by the
    token in ``name@member``.  The address is minted again and compared, so only
    a spelling the daemon itself produces is accepted.
    """

    address = parse_agent_uri(actor)
    if address is None:
        return None
    parts = member_actor_parts(address[2])
    for agent in app.agents.list():
        if parts is None:
            if str(agent.uri) == actor:
                return CellMemberRef(agent, actor)
        elif _member_address(app, agent, parts[1]) == actor:
            return CellMemberRef(agent, parts[1])
    return None


def handed_member(app: Any, actor: str) -> tuple[str, str] | None:
    """The (agent address, member) of an actor that holds handed work now."""

    inbox = getattr(app, "_inbox", None)
    if inbox is None:
        return None
    ref = member_ref(app, actor)
    if ref is None:
        return None
    if any(handoff_of(row, app.node_id) for row in inbox.pending_messages(actor)):
        return str(ref.agent.uri), ref.member
    return None


def _refuse(reason: str, message: str) -> DaemonRequestError:
    return DaemonRequestError(ipc_errors.INVALID_ARGUMENT, message, {"reason": reason})


def _text(params: Mapping[str, Any], name: str) -> str:
    value = params.get(name)
    if not isinstance(value, str) or not value.strip():
        raise _refuse(INVALID_REQUEST, f"{name} must be a non-empty string")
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
    origin = _body(source).get("origin")
    if isinstance(origin, dict) and origin:
        body["origin"] = origin
    body[HANDOFF_FIELD] = {
        "sourceMessageId": record.source_message_id,
        "rootMessageId": record.root_message_id,
        "hop": record.hop_index,
        "label": record.label,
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


def _finish(
    app: Any,
    params: Mapping[str, Any],
    source: InboxMessage,
    successor: InboxMessage | None,
    *,
    label: str,
    text: str,
    duplicate: bool,
) -> dict[str, Any]:
    """Settle the caller's row once the stored successor is the one it asked for."""

    record = handoff_of(successor, app.node_id) if successor is not None else None
    if (
        successor is None
        or record is None
        or record.label != label
        or _body(successor).get("message") != text
    ):
        raise _refuse(
            ALREADY_HANDED_OFF, "this message was already handed on with other content"
        )
    settled = app._inbox.is_acknowledged(source.message_id)
    if not settled:
        answer = app.acknowledge_message(
            "message.ack",
            {
                key: params[key]
                for key in ("actor", "from", "sessionRef", "messageId")
                if key in params
            },
        )
        settled = bool(answer.get("ok")) or app._inbox.is_acknowledged(source.message_id)
    return {
        "ok": True,
        "messageId": source.message_id,
        "handoffId": successor.message_id,
        "to": successor.recipient,
        "hop": record.hop_index,
        "duplicate": duplicate,
        "sourceSettled": settled,
    }


def hand_off_cell_work(
    app: Any, params: Mapping[str, Any], trusted_message_origin: str | None = None
) -> dict[str, Any]:
    """Hand the caller's current work to the next member of its cell."""

    if "sessionRef" not in params:
        raise DaemonRequestError(
            ipc_errors.STALE_SESSION, "a cell handoff needs the member's own session"
        )
    caller = app._authenticated_message_caller(
        params, method=HANDOFF_METHOD, trusted_origin=trusted_message_origin
    )
    message_id = _text(params, "messageId")
    label = _text(params, "label")
    text = _text(params, "message")
    not_holder = _refuse(
        NOT_CURRENT_HOP, "the caller does not hold this message as the cell's current member"
    )
    ref = member_ref(app, caller.subject)
    source = app._inbox.harness_failure_original(message_id)
    if ref is None or source is None or source.recipient != caller.subject:
        raise not_holder

    successor = app._inbox.harness_failure_original(handoff_message_id(message_id))
    if successor is not None:
        return _finish(
            app, params, source, successor, label=label, text=text, duplicate=True
        )
    if all(
        row.message_id != message_id
        for row in app._inbox.pending_messages(caller.subject)
    ):
        raise not_holder
    held = handoff_of(source, app.node_id)
    root = held.root_message_id if held is not None else source.message_id
    if root.startswith(_WORKFLOW_ID_PREFIX):
        raise _refuse(WORKFLOW_WORK, "workflow work is answered, not handed on")

    decide = getattr(app._cell_delivery, "explicit_handoff", None)
    if not callable(decide):
        raise _refuse(CELL_NOT_READY, "the cell is not ready to route work")
    route = decide(
        str(ref.agent.uri),
        member=ref.member,
        label=label,
        hop_index=held.hop_index if held is not None else 0,
    )
    if route.action != "hop" or route.member is None:
        reason = _ACTION_REASONS.get(route.action, CELL_NOT_READY)
        raise _refuse(reason, f"the cell cannot route this handoff: {reason}")
    recipient = _member_address(app, ref.agent, route.member)
    unavailable = _refuse(
        NEXT_MEMBER_UNAVAILABLE, "the next member cannot receive work now; try again later"
    )
    if app._local_delivery is None or recipient not in app._interactive_member_actors():
        raise unavailable
    if not app._local_delivery.deliver(
        _successor(
            app,
            source,
            recipient=recipient,
            text=text,
            record=CellHandoff(message_id, root, route.hop_index, label),
        )
    ):
        raise unavailable
    return _finish(
        app,
        params,
        source,
        app._inbox.harness_failure_original(handoff_message_id(message_id)),
        label=label,
        text=text,
        duplicate=False,
    )


__all__ = [
    "CellHandoff",
    "CellMemberRef",
    "HANDOFF_FIELD",
    "HANDOFF_METHOD",
    "hand_off_cell_work",
    "handed_member",
    "handoff_message_id",
    "handoff_of",
    "member_ref",
]
