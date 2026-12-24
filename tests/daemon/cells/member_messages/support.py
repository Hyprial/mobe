"""A daemon with real inbox rows and Agents whose members run in terminals.

The cell snapshot is a stand-in: composing the real registry has its own timing,
which must not decide a test.  Members are launch rows with the session ref the
daemon checks, so every request here passes the real session fence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mobe.core.domain.cells.actor.contracts import CellActorState
from mobe.core.domain.cells.actor.snapshot import CellActorMemberSnapshot, CellActorSnapshot
from mobe.core.domain.messaging.inbox import InboxService
from tests.support.members import bring_member_online


@dataclass
class Cells:
    app: Any
    tmp_path: Path
    snapshots: dict[str, CellActorSnapshot] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.app._cell_actor_registry = SimpleNamespace(snapshot=self.snapshots.get)

    def agent(self, name: str) -> str:
        if self.app.agents.get(name) is None:
            self.app.handle("agent.create", {"name": name})
        self.app._cell_actor_registry = SimpleNamespace(snapshot=self.snapshots.get)
        return str(self.app.agents.require(name).uri)

    def publish(self, name: str, entry: str | None, *members: str, connections: tuple = ()) -> None:
        self.agent(name)
        cell_id = self.app.agents.require(name).cell_id
        self.snapshots[cell_id] = CellActorSnapshot(
            cell_id=cell_id, epoch="epoch", revision=1, effective_revision=1,
            state=CellActorState.ACTIVE, entry_member=entry, connections=connections,
            members=tuple(CellActorMemberSnapshot(member, "harness") for member in members),
        )

    def start(self, name: str, member: str | None = None) -> str:
        ref = f"ref-{name}-{member or 'own'}"
        address = bring_member_online(self.app, name, ref, member=member)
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


def batch_ids(batch: dict[str, Any]) -> list[str]:
    return [item["messageId"] for item in batch["items"]]
