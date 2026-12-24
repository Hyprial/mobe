"""A daemon with real inbox rows and Agents whose members run in terminals.

The cell snapshot is a stand-in: composing the real registry has its own timing,
which must not decide a test.  Agents are therefore created before it is replaced,
and the replaced registry is detached with the stand-in when the daemon closes.
Members are launch rows with the session ref the
daemon checks, so every request here passes the real session fence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mobe.core.domain.cells.actor.contracts import CellActorState
from mobe.core.domain.cells.actor.snapshot import CellActorMemberSnapshot, CellActorSnapshot
from mobe.core.domain.messaging.inbox import DeliveryCustodyCoordinator, DeliveryCustodyFacade, InboxService
from mobe.core.domain.messaging.inbox.links.io import CorrelatedInboxEventRouter
from tests.support.actor_hosts import new_actor_host
from tests.support.members import bring_member_online


@dataclass
class Cells:
    app: Any
    tmp_path: Path
    snapshots: dict[str, CellActorSnapshot] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        composed = getattr(self.app, "_cell_actor_registry", None)
        self.app._cell_actor_registry = SimpleNamespace(
            snapshot=self.snapshots.get, detach=composed.detach if composed is not None else lambda: None,
        )

    def agent(self, name: str) -> str:
        return str(self.app.agents.require(name).uri)

    def publish(self, name: str, entry: str | None, *members: str, connections: tuple = ()) -> None:
        self.agent(name)
        cell_id = self.app.agents.require(name).cell_id
        self.snapshots[cell_id] = CellActorSnapshot(
            cell_id=cell_id, epoch="epoch", revision=1, effective_revision=1,
            state=CellActorState.ACTIVE, entry_member=entry, connections=connections,
            members=tuple(CellActorMemberSnapshot(member, "harness") for member in members),
        )

    def start(self, name: str, member: str | None = None, *, harness: str = "claude") -> str:
        ref = f"ref-{name}-{member or 'own'}"
        address = bring_member_online(self.app, name, ref, member=member, harness=harness)
        self.refs[address] = ref
        return address

    def signed(self, address: str, **fields: Any) -> dict[str, Any]:
        return {"from": address, "sessionRef": self.refs[address], **fields}

    def send(self, sender: str, target: str, text: str = "please look") -> str:
        claim = self.signed(sender) if sender in self.refs else {"from": sender}
        result = self.app.handle(
            "message.send", {**claim, "to": [target], "summary": text, "message": text}
        )
        (delivery,) = result["deliveries"]
        assert delivery["accepted"] is True, delivery
        return str(delivery["messageId"])

    def listed(self, address: str) -> list[str]:
        answer = self.app.handle("message.pending.list", self.signed(address))
        return [row["messageId"] for row in answer["messages"]]

    def batch(self, address: str, **fields: Any) -> dict[str, Any]:
        return self.app.handle("message.pending.batch", self.signed(address, **fields))

    def reply(self, address: str, message_id: str, text: str = "done") -> dict[str, Any]:
        return self.app.handle(
            "message.reply", self.signed(address, messageId=message_id, summary=text, message=text)
        )

    def rows(self, recipient: str) -> list[Any]:
        return list(self.app._inbox.pending_messages(recipient))

    def reopen_inbox(self) -> None:
        old = self.app._inbox
        old.close()
        transport = old._transport
        transport.service = InboxService(self.tmp_path / "inbox.sqlite3", transport)
        self.app._inbox = transport.service

    def use_daemon_inbox(self) -> None:
        """Read the same rows through the facade the daemon composes; only that one can wait for a change."""

        service = self.app._inbox
        service.close()
        database = self.tmp_path / "inbox.sqlite3"
        transport = service._transport
        transport.service = DeliveryCustodyFacade(
            DeliveryCustodyCoordinator(
                database, transport, CorrelatedInboxEventRouter(), node_id="node-1", actor_host=new_actor_host(),
            ),
            database,
        )
        self.app._inbox = transport.service


def batch_ids(batch: dict[str, Any]) -> list[str]:
    return [item["messageId"] for item in batch["items"]]
