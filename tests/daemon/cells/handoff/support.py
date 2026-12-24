"""Shared world of the cell handoff tests: one three-member cell and a real inbox.

The inbox is a real ``InboxService`` on a file under ``tmp_path``, so closing it
and opening the same file again is the restart the handoff has to survive.  The
cell is a published snapshot value; no actor, daemon or terminal is started.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from mobe.core.domain.cells.actor.contracts import CellActorState
from mobe.core.domain.cells.actor.snapshot import (
    CellActorMemberSnapshot,
    CellActorSnapshot,
)
from mobe.core.domain.cells.structure import StructureConnection
from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle,
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
)

CELL = "c.team"
NODE = "node-1"
TEAM = f"agent:op:{NODE}:team"
ROUTER = f"{TEAM}@router"
CODER = f"{TEAM}@coder"
REVIEWER = f"{TEAM}@reviewer"
ASKER = f"agent:op:{NODE}:asker"


def snapshot(
    *,
    state: CellActorState = CellActorState.ACTIVE,
    entry: str | None = "router",
    connections: tuple[StructureConnection, ...] = (
        StructureConnection("router", frozenset({"code"}), "coder"),
        StructureConnection("coder", frozenset({"review"}), "reviewer"),
        StructureConnection("reviewer", frozenset({"redo"}), "reviewer"),
    ),
    fail_open: str | None = None,
    members: tuple[str, ...] = ("router", "coder", "reviewer"),
) -> CellActorSnapshot:
    return CellActorSnapshot(
        cell_id=CELL,
        epoch="ce-1",
        revision=1,
        effective_revision=1,
        entry_member=entry,
        state=state,
        members=tuple(CellActorMemberSnapshot(name, "harness") for name in members),
        connections=connections,
        fail_open=fail_open,
    )


def open_inbox(tmp_path: Path) -> InboxService:
    return InboxService(
        tmp_path / "inbox.sqlite3", MemoryDeliveryTransport(), node_id=NODE
    )


def row(
    message_id: str,
    recipient: str,
    *,
    text: str = "work",
    intent: str = "request",
    sender: str = ASKER,
) -> InboxMessage:
    return InboxMessage(
        message_id=message_id,
        conversation_id="conv-1",
        sender=sender,
        recipient=recipient,
        payload=json.dumps({"message": text, "origin": {"via": "session"}}).encode(),
        intent=intent,
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=time.time_ns() // 1_000_000,
        summary=text,
    )


def pending_ids(inbox: InboxService, recipient: str) -> list[str]:
    return [item.message_id for item in inbox.pending_messages(recipient)]
