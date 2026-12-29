"""One device with the conversation interface on an in-process store."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mobe.core.domain.messaging.conversations.interface import Conversations, open_conversations
from tests.daemon.orgfs.coordinator.support import Node, clone_node, doc_id_of

ANN, BOB = "user:u.ann", "user:u.bob"
HELPER = "agent:ann:mac:a." + "h" * 26
WORKER = "agent:bob:pc:a." + "k" * 26
GROUP = "g." + "a" * 26


class Placement:
    def __init__(self, fs: Any, space: str) -> None:
        self.store, self.space = fs, space

    def fs(self) -> Any:
        return self.store

    read_fs = fs

    def authority(self) -> str:
        return "user:home"

    def read_spaces(self, fs: Any, authority: str) -> tuple[str, ...]:
        return (self.space,)

    def write_space(self, authority: str) -> str:
        return self.space


class Device:
    """A store, its arrival index and the interface; ``restart`` keeps the disk only."""

    def __init__(self, path: Path, name: str, delivery: Any = None) -> None:
        self.delivery = delivery
        self.path, self.name, self.now = path, name, 1_000
        self.logged: list[str] = []
        self.node = Node(f"user:{name}", name)
        self.space = self.node.fs.create_space("home").space_id
        self._start()

    def _start(self) -> None:
        self.talk: Conversations
        self.talk, self._close = open_conversations(
            Placement(self.node.fs, self.space), self.path / f"{self.name}.sqlite3",
            device=self.name, clock_ms=self.clock, log=self.logged.append, delivery=self.delivery,
        )

    def clock(self) -> int:
        self.now += 1
        return self.now

    def restart(self) -> None:
        self._close()
        before = self.node
        self.node = clone_node(before, self.space, before.author, before.node_id)
        before.close()
        self._start()

    def lose_index(self) -> None:
        """Start again without the local index; the files stay."""

        self._close()
        (self.path / f"{self.name}.sqlite3").unlink()
        self._start()

    def stored(self, conversation: str) -> list[dict[str, Any]]:
        """Every entry of the file as it is written."""

        fs, path = self.node.fs, self.file(conversation)
        return [json.loads(raw) for raw in fs.read_entries(self.space, path, fs.entry_keys(self.space, path)).values()]

    def file(self, conversation: str) -> str:
        return f"conversations/{conversation}.conversation"

    def pull(self, other: Device, conversation: str) -> None:
        """Take what this device lacks of a conversation the other has too."""

        mine, theirs = self.node.fs.sync_host(self.space), other.node.fs.sync_host(other.space)
        here = doc_id_of(self.node.fs, self.space, self.file(conversation))
        there = doc_id_of(other.node.fs, other.space, other.file(conversation))
        update, vector = theirs.read_update(there, mine.read_vectors((here,))[here])
        mine.apply_remote(here, update, vector, other.name)

    def raw(self, conversation: str, key: str, value: str) -> None:
        """An entry as another version might write it."""

        self.node.fs.put_entry(self.space, self.file(conversation), key, value)

    def close(self) -> None:
        self._close()
        self.node.close()


def texts(items: Any) -> list[str]:
    return [getattr(item, "message", item).text for item in items]
