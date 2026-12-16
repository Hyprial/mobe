"""Pin the two verified account ends and require the exact participant ACL on use."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import Any

from mobe.core.domain.messaging.interface import (
    block_path, default_conversation_id, endpoint_key, update_blocks,
    RecordUnavailable, conversation_pair_key, record_identity, user_pair,
)
from mobe.kernel import canonical_user_uri

from .channel import Channel


def conversation(left: str, right: str) -> str:
    return default_conversation_id(endpoint_key(left), endpoint_key(right))


@dataclass(frozen=True, slots=True)
class Pair:
    source: str
    user: str
    mine: str
    owner: str

    @property
    def cell(self) -> str:
        key = conversation_pair_key(self.source, self.user)
        if key is None or not user_pair(self.source, self.user):
            raise ValueError("invalid direct user pair")
        return record_identity(self.mine, key, conversation(self.source, self.user), self.source, self.user)

    @property
    def owners(self) -> list[str]:
        return sorted((self.mine, self.owner))

    def allowed(self, fs: Any, info: Any) -> bool:
        if (info is None or info.name != "mobe-chat" or info.owner != self.owners[0]
                or self.mine != fs.author or self.owner == self.mine):
            return False
        meta = fs.space_meta(info.space_id)
        members = tuple(fs.members(info.space_id))
        return (meta.get("kind") == "mobe-chat" and meta.get("owners") == self.owners
                and meta.get("conversation") == self.cell and sorted(m.user for m in members) == self.owners
                and all(m.mode == "rw" for m in members))


@dataclass(frozen=True, slots=True)
class Peer(Pair):
    link: Channel

    @property
    def device(self) -> str:
        return self.link.remote.node

    @property
    def org(self) -> str:
        return self.link.org


class DirectRooms:
    def __init__(self, app: Any, store: Any) -> None:
        self.app = app
        self.store = store
        self.lock = Lock()

    def _source(self) -> str:
        uid = self.app._bound_inbox_uid()
        return canonical_user_uri(uid) if uid else ""

    def known_owner(self, user: str) -> str | None:
        return next((owner for _, _, peer, _, owner in self.store.direct_spaces(self._source())
                     if peer == user), None)

    def compatible(self, peer: Peer) -> bool:
        if not user_pair(peer.source, peer.user) or self._source() != peer.source:
            return False
        for _, _, user, mine, owner in self.store.direct_spaces(peer.source):
            if (peer.user == user or peer.owner == owner) and (peer.user, peer.mine, peer.owner) != (user, mine, owner):
                return False
        return True

    def ensure(self, peer: Peer) -> str:
        with self.lock:
            fs = self.app._conversation_placement.read_fs()
            if fs.author != peer.mine or not self.compatible(peer):
                raise ValueError("direct participant mismatch")
            space = peer.link.space_id()
            info = next((s for s in fs.spaces() if s.space_id == space), None)
            if info is None:
                if fs.author == peer.owners[0]:
                    info = fs.create_space("mobe-chat", space_id=space)
                    fs.update_space_meta(space, {
                        "kind": "mobe-chat", "owners": peer.owners, "conversation": peer.cell,
                    })
                    update_blocks(fs, space, peer.cell, lambda values: values.update({"direct:cell": peer.cell}))
                    fs.invite(space, peer.owner, "rw")
                else:
                    info = fs.join(space, timeout=3.0)
            if not peer.allowed(fs, info) or self._source() != peer.source:
                raise ValueError("invalid direct chat membership")
            self.document(peer, space)
            self.store.bind_direct(space, peer.cell, peer.source, peer.user, peer.mine, peer.owner)
            return space

    def document(self, peer: Peer, space: str) -> str:
        fs = self.app._conversation_placement.read_fs()
        node = fs.stat(space, block_path(peer.cell))
        if node.kind != "doc" or not node.doc_id:
            raise ValueError("missing shared conversation document")
        return node.doc_id

    def authorized(self, fs: Any) -> dict[str, Pair]:
        source = self._source()
        rows = self.store.direct_spaces(source) if source else ()
        if not rows:
            return {}
        spaces = {s.space_id: s for s in fs.spaces()}
        result = {}
        for space, cell, user, mine, owner in rows:
            pair = Pair(source, user, mine, owner)
            if pair.cell == cell and pair.allowed(fs, spaces.get(space)):
                result[space] = pair
        return result

    def ready(self, peer: Peer) -> bool:
        fs = self.app._conversation_placement.read_fs()
        actual = self.authorized(fs).get(peer.link.space_id())
        return actual == Pair(peer.source, peer.user, peer.mine, peer.owner)

    def writable(self, fs: Any, cell: str, entries: Any) -> str | None:
        if not any(user_pair(e.sender, e.recipient) for e in entries):
            return None
        for space, pair in self.authorized(fs).items():
            if pair.cell == cell and all(
                {e.sender, e.recipient} == {pair.source, pair.user}
                and e.conversation_id == conversation(pair.source, pair.user) for e in entries
            ):
                if not fs.stat(space, block_path(cell)).doc_id:
                    raise RecordUnavailable("missing shared conversation document")
                return space
        raise RecordUnavailable("missing direct conversation space")
