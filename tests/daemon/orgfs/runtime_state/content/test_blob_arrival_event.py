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
from threading import Event, get_ident
import time
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import NodeIndex, StateTree
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import (
    ORGFS_BLOB_CHUNK_BYTES,
    BlobMissing,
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
    owner.sync(space_id)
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
    eventually(lambda: member.fs.join(space))
    assert digest is not None
    eventually(lambda: _equal(member.fs.stat(space, "image.bin").content_state, "arrived"))
    assert member.runtime is not None
    assert member.runtime.blobs.references(space, digest) == ()
    return member, space, local, digest


def _first_reply(
    peer: Peer, space: str, digest: str, *, offset: int = 0, author: str = MEMBER,
) -> bytes:
    assert peer.runtime is not None
    request = encode_request(space, digest, offset, requester_node="node-reader", requester_author=author)
    return peer.runtime._node_queries._answer_blob("", request, True)  # noqa: SLF001


def _block_reply(
    peer: Peer, space: str, digest: str, *, offset: int = 0, author: str = MEMBER,
) -> bytes:
    """The answer after asking again on ``busy``, as a requester does."""
    deadline = time.monotonic() + 5.0
    while True:
        reply = _first_reply(peer, space, digest, offset=offset, author=author)
        if json.loads(reply).get("code") != "busy" or time.monotonic() >= deadline:
            return reply
        time.sleep(0.01)


@pytest.mark.parametrize("second_read", ["ledger", "catalog", "ledger-again"])
def test_block_request_during_reference_transition(peers, monkeypatch, second_read):
    member, space, _local, digest = _catalog_blob(peers)
    runtime = member.runtime
    assert runtime is not None
    store = runtime.blobs
    read = store.get_referenced_chunk
    first_miss, continue_lookup = Event(), Event()
    node_id = member.fs.stat(space, "image.bin").node_id
    row_reads = 0
    reader = None
    owner = next(peer for peer in peers.nodes if peer.author == OWNER)
    owner.close()

    def observe(request):
        nonlocal row_reads
        if get_ident() != reader or request["spaceId"] != space or request["digest"] != digest:
            return read(request)
        row_reads += 1
        if row_reads == 1:
            result = read(request)
            assert result is None
            first_miss.set()
            assert continue_lookup.wait(5)
            return result
        assert row_reads == 2
        if second_read == "ledger":
            return read(request)
        assert store.references(space, digest)
        member.fs.write_bytes(space, "image.bin", PAYLOAD)
        store.release(space, digest)
        result = read(request)
        assert result is None
        if second_read == "ledger-again":
            store.pin(space, digest, "replica")
            member.fs.write_bytes(space, "image.bin", b"replacement")
        return result

    def answer():
        nonlocal reader
        reader = get_ident()
        return _first_reply(member, space, digest)

    monkeypatch.setattr(store, "get_referenced_chunk", observe)
    with ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(answer)
        try:
            assert first_miss.wait(5)
            store.pin(space, digest, "replica")
            assert store.references(space, digest)
            replacement = member.fs.write_bytes(space, "image.bin", b"replacement")
            assert replacement.node_id == node_id and replacement.blob_hash != digest
            assert store.references(space, digest)
        finally:
            continue_lookup.set()
        reply = request.result(timeout=5)
    body = json.loads(reply)
    if second_read == "ledger":
        assert body["type"] == "orgfs-blob-chunk", body
        assert assemble(digest, [reply]) == PAYLOAD
    else:
        assert body["code"] == "busy", body
    assert row_reads == 2
    assert bool(store.references(space, digest)) is (second_read != "catalog")
    assert assemble(digest, [_block_reply(member, space, digest)]) == PAYLOAD


@pytest.mark.parametrize("cutpoint", ["before-space-lock", "after-space-lock"])
def test_block_node_lookup_defers_while_another_space_is_creating(peers, monkeypatch, cutpoint):
    member, space, _local, digest = _catalog_blob(peers)
    runtime = member.runtime
    assert runtime is not None
    facade = member.fs
    actual_lock = facade._space_lock(space)
    open_store = facade._store_factory
    lookup, creating, release = Event(), Event(), Event()
    reader = None
    next(peer for peer in peers.nodes if peer.author == OWNER).close()

    def paused_open(space_id, create):
        if create:
            creating.set()
            assert release.wait(5)
        return open_store(space_id, create)

    def create_space():
        assert lookup.wait(5)
        return facade.create_space("other")

    class ObserveLock:
        def acquire(self, *args, **kwargs):
            acquired = actual_lock.acquire(*args, **kwargs)
            if acquired and get_ident() == reader:
                lookup.set()
                assert creating.wait(5)
            return acquired

        def release(self):
            return actual_lock.release()

    read = runtime.blobs.get_referenced_chunk

    def observe_read(request):
        result = read(request)
        if get_ident() == reader and request["digest"] == digest:
            assert result is None
            lookup.set()
            assert creating.wait(5)
        return result

    def answer():
        nonlocal reader
        reader = get_ident()
        deadline = time.monotonic() + 5.0
        while True:
            if cutpoint == "after-space-lock":
                facade._registry(space).doc_index = None
            reply = _first_reply(member, space, digest)
            if lookup.is_set() or time.monotonic() >= deadline:
                return reply
            time.sleep(0.01)

    monkeypatch.setattr(facade, "_store_factory", paused_open)
    if cutpoint == "before-space-lock":
        monkeypatch.setattr(runtime.blobs, "get_referenced_chunk", observe_read)
    else:
        monkeypatch.setitem(facade._space_locks, space, ObserveLock())
    with ThreadPoolExecutor(max_workers=2) as pool:
        creation = pool.submit(create_space)
        reply = pool.submit(answer)
        try:
            assert creating.wait(5)
            assert json.loads(reply.result(timeout=1))["code"] == "busy"
            acquired = actual_lock.acquire(blocking=False)
            if acquired:
                actual_lock.release()
            assert acquired
        finally:
            release.set()
        creation.result(timeout=5)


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
    member.fs._registry(space).doc_index = None
    lock = member.fs._space_lock(space)
    with ThreadPoolExecutor(max_workers=1) as worker, lock:
        reply = worker.submit(_first_reply, member, space, digest).result(timeout=3)
        assert json.loads(reply)["code"] == "busy"
        other = worker.submit(_block_reply, member, local, digest).result(timeout=3)
        assert assemble(digest, [other]) == PAYLOAD
        fast = worker.submit(_block_reply, member, space, pinned).result(timeout=3)
        assert assemble(pinned, [fast]) == b"stored locally"
        refused = worker.submit(_block_reply, member, space, digest, author="user:other").result(timeout=3)
        assert json.loads(refused)["code"] == "not-a-member"


def test_an_unrelated_write_does_not_restart_a_block_transfer(peers: Peers, monkeypatch: pytest.MonkeyPatch) -> None:
    chunk_size = ORGFS_BLOB_CHUNK_BYTES
    payload = b"a" * (2 * chunk_size + 17)
    holder, space, _local, digest = _catalog_blob(peers, payload)
    owner = peers.nodes[0]
    reader_author = "user:reader@example"
    owner.fs.invite(space, reader_author, "rw")
    reader = peers.add("node-reader", reader_author)
    eventually(lambda: reader.fs.join(space))
    peers.pull_all(space)
    node_id = reader.fs.stat(space, "image.bin").node_id
    assert reader.runtime is not None and holder.runtime is not None
    assert not reader.runtime.blobs.contains(digest)
    assert holder.runtime.blobs.references(space, digest) == ()
    owner.close()

    session = reader.sync(space).session
    query = session.query
    store = holder.fs._registry(space).store
    commit = store.commit
    writing, release = Event(), Event()
    replies: list[tuple[int, list[str]]] = []

    def paused_commit(batch):
        writing.set()
        assert release.wait(5)
        return commit(batch)

    monkeypatch.setattr(store, "commit", paused_commit)
    with ThreadPoolExecutor(max_workers=1) as worker:
        write = None

        def observe_query(key, request, **kwargs):
            nonlocal write
            if not key.endswith(digest):
                return query(key, request, **kwargs)
            offset = json.loads(request).get("offset", 0)
            second_chunk = offset == chunk_size and write is None
            if second_chunk:
                write = worker.submit(holder.fs.write_text, space, "notes.md", "unrelated update")
            try:
                if second_chunk:
                    assert writing.wait(5)
                frames = query(key, request, **kwargs)
                bodies = [json.loads(frame.payload) for frame in frames]
                replies.append((offset, [body.get("code", body["type"]) for body in bodies]))
                return frames
            finally:
                if second_chunk:
                    release.set()

        monkeypatch.setattr(session, "query", observe_query)
        try:
            arrived = reader.runtime.await_content(space, node_id, deadline_monotonic=time.monotonic() + 8)
        finally:
            release.set()
        assert write is not None
        write.result(timeout=5)

    first_second_chunk = next(codes for offset, codes in replies if offset == chunk_size)
    assert "orgfs-blob-chunk" in first_second_chunk, replies
    assert sum(offset == 0 for offset, _codes in replies) == 1, replies
    assert arrived and reader.fs.read_bytes(space, "image.bin") == payload


@pytest.mark.parametrize("health_flag", ["broken", "suspect"])
def test_an_unready_node_projection_returns_unavailable(peers: Peers, monkeypatch: pytest.MonkeyPatch, health_flag: str) -> None:
    member, space, _local, digest = _catalog_blob(peers)
    assert assemble(digest, [_block_reply(member, space, digest)]) == PAYLOAD
    monkeypatch.setattr(member.fs._registry(space), health_flag, True)
    assert json.loads(_block_reply(member, space, digest))["code"] == "unavailable"


def test_a_reloaded_catalog_without_its_root_returns_unavailable(peers: Peers, monkeypatch: pytest.MonkeyPatch) -> None:
    member, space_id, _local, digest = _catalog_blob(peers)
    peers.disconnect(peers.nodes[0])
    facade = member.fs
    space, registry = facade._space(space_id), facade._registry(space_id)
    assert assemble(digest, [_block_reply(member, space_id, digest)]) == PAYLOAD
    before = registry.doc_index
    rootless = StateTree(client_id=98765, update=registry.tree.doc.get_update())
    del rootless.nodes["root"]
    load = registry.store.load
    monkeypatch.setattr(
        registry.store, "load",
        lambda doc, **options: rootless.doc.get_update() if doc == "tree" else load(doc, **options),
    )
    with facade._space_lock(space_id):
        assert facade._rebuild(space, registry)
        index = facade._bound_index(space, registry)
    assert index is not before and index.has_blob(digest)
    assert json.loads(_block_reply(member, space_id, digest))["code"] == "unavailable"


def test_a_missing_local_block_requires_a_locked_recheck(peers: Peers, monkeypatch: pytest.MonkeyPatch) -> None:
    member, space, _local, digest = _catalog_blob(peers)
    assert member.runtime is not None
    assert assemble(digest, [_block_reply(member, space, digest)]) == PAYLOAD
    reads = Event()

    def missing(_request):
        reads.set()
        raise BlobMissing(digest)

    monkeypatch.setattr(member.runtime.blobs, "get_chunk", missing)
    with ThreadPoolExecutor(max_workers=1) as worker, member.fs._space_lock(space):
        reply = worker.submit(_first_reply, member, space, digest).result(timeout=3)
        assert reads.is_set()
        assert json.loads(reply)["code"] == "busy"
    assert json.loads(_block_reply(member, space, digest))["code"] == "unknown-blob"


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
    registry = member.fs._registry(space)
    old_index = registry.doc_index
    assert old_index is not None and old_index.has_blob(digest)
    owner.fs.remove(space, "image.bin", permanent=True)
    eventually(lambda: _equal(member.fs.listdir(space, ""), ()))
    assert registry.doc_index is not old_index
    assert member.runtime is not None
    assert member.runtime.blobs.references(space, digest) == ()
    assert decode_chunk(_block_reply(member, local, digest))["length"] == len(PAYLOAD)

    def unexpected_read(_request: object) -> bytes:
        pytest.fail("a block without a reference should not be read")

    monkeypatch.setattr(member.runtime.blobs, "get_chunk", unexpected_read)
    assert json.loads(_block_reply(member, space, digest))["code"] == "unknown-blob"


def test_block_lookup_uses_the_rebuilt_projection_after_two_failures(peers: Peers, monkeypatch: pytest.MonkeyPatch) -> None:
    member, space, _local, digest = _catalog_blob(peers)
    owner = peers.nodes[0]
    peers.disconnect(owner)
    tree = owner.fs._registry(space).tree.doc
    before = tree.get_state()
    owner.fs.remove(space, "image.bin", permanent=True)
    tree = owner.fs._registry(space).tree.doc
    owner.close()

    failures = 0

    def fail_projection(*_args):
        nonlocal failures
        failures += 1
        raise RuntimeError("projection failed")

    with monkeypatch.context() as patch:
        patch.setattr(member.fs, "_project_remote_tree", fail_projection)
        with pytest.raises(OrgFsError) as raised:
            member.fs.apply_remote(space, "tree", tree.get_update(before), tree.get_state(), owner.node_id)
    assert raised.value.code == "SUBMIT_OUTCOME_UNKNOWN"
    assert failures == 2

    registry = member.fs._registry(space)
    assert not registry.suspect and not registry.broken
    with pytest.raises(OrgFsError) as removed_lookup:
        member.fs.stat(space, "image.bin")
    assert removed_lookup.value.code == "unknown-doc"
    assert registry.doc_index is None or not registry.doc_index.has_blob(digest)
    assert member.runtime is not None and member.runtime.blobs.references(space, digest) == ()

    def unexpected_read(_request: object) -> bytes:
        pytest.fail("a block without a reference should not be read")

    monkeypatch.setattr(member.runtime.blobs, "get_chunk", unexpected_read)
    from_bound_index = json.loads(_block_reply(member, space, digest))["code"]
    registry.doc_index = None
    from_strict_lookup = json.loads(_block_reply(member, space, digest))["code"]
    assert from_bound_index == from_strict_lookup == "unknown-blob"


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
