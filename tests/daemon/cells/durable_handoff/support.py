"""Shared world of the cell handoff tests: one three-member cell and a real inbox.

The inbox is a real ``InboxService`` on a file under ``tmp_path``, so closing it
and opening the same file again is the restart the handoff has to survive.  The
cell is a published snapshot value; no actor, daemon or terminal is started.

``World`` wires the inbox and the local delivery with the application's own claim
check, as the daemon does, and with a presence that has nobody online.  The usual
presence stand-in calls everyone online and would hide every unclaimed address.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.runtime.cell_results.handoff import hand_off_cell_work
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
from mobe.core.domain.messaging.inbox.links.local_link import LocalFirstDeliveryTransport
from mobe.kernel import DaemonRequestError, ipc_errors

CELL = "c.team"
NODE = "node-1"
TEAM = f"agent:op:{NODE}:team"
ROUTER = f"{TEAM}@router"
CODER = f"{TEAM}@coder"
REVIEWER = f"{TEAM}@reviewer"
ASKER = f"agent:op:{NODE}:asker"
SESSIONS = {ROUTER: "s-router", CODER: "s-coder", REVIEWER: "s-reviewer"}
OWN_SESSION = "s-team"
METHOD = "test.cell_handoff"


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
    adapters: tuple[str, ...] = (),
) -> CellActorSnapshot:
    return CellActorSnapshot(
        cell_id=CELL,
        epoch="ce-1",
        revision=1,
        effective_revision=1,
        entry_member=entry,
        state=state,
        members=tuple(
            CellActorMemberSnapshot(name, "adapter" if name in adapters else "harness")
            for name in members
        ),
        connections=connections,
        fail_open=fail_open,
    )


def open_inbox(
    tmp_path: Path,
    *,
    transport: Any = None,
    claimed: Callable[[str], bool | None] | None = None,
) -> InboxService:
    return InboxService(
        tmp_path / "inbox.sqlite3",
        MemoryDeliveryTransport() if transport is None else transport,
        node_id=NODE,
        recipient_claimed=claimed,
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


class NobodyOnline:
    def actor_online(self, _actor: str) -> bool:
        return False

    def online_actors(self) -> tuple[str, ...]:
        return ()

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()


@dataclass
class World:
    app: Any
    tmp_path: Path
    cell: CellActorSnapshot

    @property
    def agent_address(self) -> str:
        return str(self.app.agents.get("team").uri)

    @property
    def inbox(self) -> InboxService:
        return self.app._inbox

    def restart(self) -> None:
        self.inbox.close()
        claimed = self.app._local_recipient_claimed
        transport = LocalFirstDeliveryTransport(
            MemoryDeliveryTransport(),
            origin_node=NODE,
            local_node_id=NODE,
            local_owner="op",
            recipient_claimed=claimed,
        )
        inbox = open_inbox(self.tmp_path, transport=transport, claimed=claimed)
        transport.bind_receiver(inbox.receive)
        self.app._inbox = inbox
        self.app._local_delivery = transport

    def params(self, actor: str, message_id: str, label: str, text: str) -> dict[str, Any]:
        return {
            "from": actor,
            "sessionRef": SESSIONS.get(actor, OWN_SESSION),
            "messageId": message_id,
            "label": label,
            "message": text,
        }

    def hand_off(
        self, actor: str, message_id: str, label: str = "code", text: str = "please build"
    ) -> dict[str, Any]:
        return hand_off_cell_work(
            self.app, self.params(actor, message_id, label, text), method=METHOD
        )

    def refused(self, *args: Any, **kwargs: Any) -> str:
        with pytest.raises(DaemonRequestError) as raised:
            self.hand_off(*args, **kwargs)
        assert raised.value.code == ipc_errors.INVALID_ARGUMENT
        return raised.value.data["reason"]
