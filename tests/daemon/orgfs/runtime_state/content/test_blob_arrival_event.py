# Decisions (phase F4, item 5, real-node finding R2-10, 2026-11-25):
# - A binary file born on another node reaches a watcher as one ``created``
#   event whose node reports ``content_state == "pending"``: blobs are fetched
#   on demand (design §4.2, the runtime's ``await_content`` / ``fetch_blob``),
#   so the tree row is ahead of the bytes.  The legacy runtime emitted
#   nothing more either.  To tell a subscriber when the bytes are readable,
#   the state runtime reports a stored fetch to the facade, which emits one
#   ``modified`` event (an existing kind; no new public value) for every live
#   node of that space naming the digest, once per node and digest.
# - The watcher reads inside the callback: on the ``modified`` event the
#   bytes are there.  A second provisioning of the same blob emits nothing.
"""A remote blob's arrival is one ``modified`` event."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import time
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import NodeIndex
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import (
    ORGFS_BLOB_CHUNK_BYTES,
    assemble,
    decode_chunk,
    encode_request,
)

from ..support import Peer, Peers, eventually, holds

OWNER = "user:owner@example"
MEMBER = "user:member@example"
PAYLOAD = b"\x00binary\xff" * 512


class _Seen:
    def __init__(self, peer: Peer, space_id: str) -> None:
        self.peer = peer
        self.space_id = space_id
        self.rows: list[tuple[str, str, str]] = []
        peer.fs.watch(space_id, "**", self)

    def __call__(self, event) -> None:
        try:
            value = "bytes" if self.peer.fs.read_bytes(self.space_id, f"id:{event.node.node_id}") == PAYLOAD else "other"
        except OrgFsError as error:
            value = f"<{error.code}>"
        self.rows.append((event.kind, event.node.content_state, value))


def _equal(actual: object, expected: object) -> None:
    assert actual == expected


def test_a_remote_blob_reports_its_arrival_once(peers: Peers) -> None:
    owner = peers.add("node-owner", OWNER)
    member = peers.add("node-member", MEMBER)
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, MEMBER, "rw")
    member.fs.join(space_id)
    seen = _Seen(member, space_id)

    written = owner.fs.write_bytes(space_id, "image.bin", PAYLOAD)
    eventually(lambda: _equal(seen.rows, [("created", "pending", "<content-pending>")]))
    assert member.runtime is not None

    assert member.runtime.await_content(space_id, written.node_id, deadline_monotonic=time.monotonic() + 5)

    expected = [("created", "pending", "<content-pending>"), ("modified", "arrived", "bytes")]
    eventually(lambda: _equal(seen.rows, expected))
    assert member.runtime.await_content(space_id, written.node_id, deadline_monotonic=time.monotonic() + 5)
    member.runtime.fetch_blob(space_id, str(written.blob_hash))
    holds(lambda: _equal(seen.rows, expected), duration=0.3)


def _catalog_blob(peers: Peers, payload: bytes = PAYLOAD) -> tuple[Peer, str, str, str]:
    owner = peers.add("node-owner", OWNER)
    member = peers.add("node-member", MEMBER)
    local = member.fs.create_space("local").space_id
    digest = member.fs.write_bytes(local, "image.bin", payload).blob_hash
    space = owner.fs.create_space("team").space_id
    owner.fs.write_bytes(space, "image.bin", payload)
    owner.fs.invite(space, MEMBER, "rw")
    member.fs.join(space)
    assert digest is not None
    assert member.fs.listdir(space, "")[0].content_state == "arrived"
    assert member.runtime is not None
    assert member.runtime.blobs.references(space, digest) == ()
    return member, space, local, digest


def _block_reply(
    peer: Peer, space: str, digest: str, *, offset: int = 0, author: str = MEMBER,
) -> bytes:
    assert peer.runtime is not None
    request = encode_request(space, digest, offset, requester_node="node-reader", requester_author=author)
    return peer.runtime._node_queries._answer_blob("", request, True)  # noqa: SLF001


@pytest.mark.parametrize("state", ["current", "reopened", "trash"])
def test_catalog_file_with_local_bytes_answers_block_requests(peers: Peers, state: str) -> None:
    member, space, local, digest = _catalog_blob(peers)
    if state == "reopened":
        member.reopen()
    elif state == "trash":
        member.fs.remove(space, "image.bin")
        assert len(member.fs.trash(space)) == 1
    assert assemble(digest, [_block_reply(member, space, digest)]) == PAYLOAD
    assert assemble(digest, [_block_reply(member, local, digest)]) == PAYLOAD
    assert member.runtime is not None
    assert member.runtime.blobs.references(space, digest) == ()
    assert member.runtime.blobs.references(local, digest) == ((local, digest, "own-write"),)


def test_a_block_lookup_returns_busy_when_the_space_lock_is_held(peers: Peers) -> None:
    member, space, local, digest = _catalog_blob(peers)
    pinned = member.fs.write_bytes(space, "another.bin", b"stored locally").blob_hash
    assert pinned is not None
    lock = member.fs._space_lock(space)
    with ThreadPoolExecutor(max_workers=1) as worker, lock:
        reply = worker.submit(_block_reply, member, space, digest).result(timeout=3)
        assert json.loads(reply)["code"] == "busy"
        other = worker.submit(_block_reply, member, local, digest).result(timeout=3)
        assert assemble(digest, [other]) == PAYLOAD
        fast = worker.submit(_block_reply, member, space, pinned).result(timeout=3)
        assert assemble(pinned, [fast]) == b"stored locally"
        refused = worker.submit(_block_reply, member, space, digest, author="user:other").result(timeout=3)
        assert json.loads(refused)["code"] == "not-a-member"


def test_an_unready_node_projection_returns_unavailable(peers: Peers, monkeypatch: pytest.MonkeyPatch) -> None:
    member, space, _local, digest = _catalog_blob(peers)
    monkeypatch.setattr(member.fs._registry(space), "broken", True)
    assert json.loads(_block_reply(member, space, digest))["code"] == "unavailable"


@pytest.mark.parametrize("catalog", [False, True], ids=["written", "catalog"])
def test_permanent_file_removal_keeps_the_other_space_serving(
    peers: Peers, monkeypatch: pytest.MonkeyPatch, catalog: bool,
) -> None:
    if catalog:
        member, space, local, digest = _catalog_blob(peers)
        owner = next(peer for peer in peers.nodes if peer.author == OWNER)
    else:
        owner = member = peers.add("node-member", MEMBER)
        space = member.fs.create_space("team").space_id
        local = member.fs.create_space("local").space_id
        digest = member.fs.write_bytes(space, "image.bin", PAYLOAD).blob_hash
        assert digest is not None
        assert member.fs.write_bytes(local, "image.bin", PAYLOAD).blob_hash == digest
    for held in (space, local):
        assert decode_chunk(_block_reply(member, held, digest))["length"] == len(PAYLOAD)
    owner.fs.remove(space, "image.bin", permanent=True)
    eventually(lambda: _equal(member.fs.listdir(space, ""), ()))
    assert member.runtime is not None
    assert member.runtime.blobs.references(space, digest) == ()
    assert decode_chunk(_block_reply(member, local, digest))["length"] == len(PAYLOAD)

    def unexpected_read(_request: object) -> bytes:
        pytest.fail("a block without a reference should not be read")

    monkeypatch.setattr(member.runtime.blobs, "get_chunk", unexpected_read)
    assert json.loads(_block_reply(member, space, digest))["code"] == "unknown-blob"


def test_many_chunks_reuse_the_catalog_index(peers: Peers, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"a" * (3 * ORGFS_BLOB_CHUNK_BYTES + 2)
    member, space, _local, digest = _catalog_blob(peers, payload)
    registry = member.fs._registry(space)
    original = NodeIndex.__init__
    builds = 0

    def count(index: NodeIndex, nodes: Any) -> None:
        nonlocal builds
        builds += 1
        original(index, nodes)

    monkeypatch.setattr(NodeIndex, "__init__", count)
    registry.doc_index = None
    for offset in range(0, len(payload), ORGFS_BLOB_CHUNK_BYTES):
        chunk = decode_chunk(_block_reply(member, space, digest, offset=offset))
        assert chunk["offset"] == offset
        assert chunk["length"] == min(ORGFS_BLOB_CHUNK_BYTES, len(payload) - offset)
    assert builds == 1
    assert member.runtime is not None
    assert member.runtime.blobs.references(space, digest) == ()
