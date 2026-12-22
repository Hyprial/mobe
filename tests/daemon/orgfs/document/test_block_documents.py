"""CRDT map content is one file, with independent block updates."""

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
import json

import pytest
from pycrdt import Map

from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import ORGFS_TEXT_MAX, _ContentDocument
from mobe.core.edge.adapters.storage.replicated_spaces.membership import Accepted
from mobe.core.edge.adapters.storage.replicated_spaces.membership.staged import StagedDoc
from mobe.core.edge.adapters.storage.replicated_spaces.state import FileStateStore
from tests.daemon.orgfs.coordinator.support import EMPTY, Node, clone_node, doc_id_of


def wire(**blocks):
    return json.dumps(blocks, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def test_concurrent_edits_to_different_blocks_merge_and_reopen():
    initial = _ContentDocument(client_id=1)
    initial.set(wire(a="甲", b="乙"), blocks=True)
    left = _ContentDocument(client_id=2, update=initial.export())
    right = _ContentDocument(client_id=3, update=initial.export())
    left.set(wire(a="A", b="乙"), blocks=True)
    right.set(wire(a="甲", b="B", c="新增"), blocks=True)
    l_delta, r_delta = left.export(), right.export()
    left.update(r_delta)
    right.update(l_delta)
    assert left.value() == right.value() == wire(a="A", b="B", c="新增")
    reopened = _ContentDocument(update=left.export())
    assert reopened.value() == left.value()
    assert set(reopened.doc.get("blocks", type=Map).keys()) == {"a", "b", "c"}
    assert StagedDoc("content", left.export()).materialize().text == left.value()


def test_blocks_and_plain_text_cannot_overwrite_each_other():
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    space = fs.create_space("meeting").space_id
    fs.write_text(space, "notes", wire(one="text"), create_only=True, blocks=True)
    snapshot = fs.read_text_snapshot(space, "notes")
    fs.write_text(space, "notes", wire(one="edit"), expect_version=snapshot.version, blocks=True)
    assert fs.read_text(space, "notes")[0] == wire(one="edit")
    with pytest.raises(OrgFsError, match="stale-write"):
        fs.write_text(space, "notes", wire(one="late"), expect_version=snapshot.version, blocks=True)
    with pytest.raises(OrgFsError):
        fs.write_text(space, "notes", "plain")
    fs.write_text(space, "other", "ordinary")
    with pytest.raises(OrgFsError):
        fs.write_text(space, "other", wire(one="foo"), blocks=True)
    assert fs.read_text(space, "other")[0] == "ordinary"


def test_atomic_marker_key_is_a_regular_block_key():
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    space = fs.create_space("marker").space_id
    value = {"__mobe_atomic_json__": "ordinary"}
    fs.write_text(space, "marker", wire(**value), create_only=True, blocks=True)

    assert json.loads(fs.read_text(space, "marker")[0]) == value


def test_large_block_map_exceeding_text_max_appends_updates_and_rehydrates(tmp_path):
    chunk = "a" * (1_500_000)

    def stores(space_id: str, create: bool) -> FileStateStore:
        return FileStateStore.open(tmp_path / space_id, create=create)

    fs = LocalOrgFs(author="user:alice", store_factory=stores, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    try:
        space = fs.create_space("feed").space_id
        fs.mkdir(space, "conv")
        initial = {"b1": chunk, "b2": chunk, "b3": chunk}
        assert len(wire(**initial).encode("utf-8")) > ORGFS_TEXT_MAX
        fs.write_text(space, "conv/blocks.json", wire(**initial), create_only=True, blocks=True)

        snap1 = fs.read_text_snapshot(space, "conv/blocks.json")
        assert json.loads(snap1.content) == initial

        appended = {**initial, "b4": chunk}
        fs.write_text(
            space, "conv/blocks.json", wire(**appended), expect_version=snap1.version, blocks=True,
        )
        snap2 = fs.read_text_snapshot(space, "conv/blocks.json")
        assert json.loads(snap2.content) == appended

        updated = {**appended, "b2": "updated-" + chunk[:100]}
        fs.write_text(
            space, "conv/blocks.json", wire(**updated), expect_version=snap2.version, blocks=True,
        )
        snap3 = fs.read_text_snapshot(space, "conv/blocks.json")
        assert json.loads(snap3.content) == updated
    finally:
        fs.close_effects()

    reopened = LocalOrgFs(author="user:alice", store_factory=stores, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    try:
        reopened.load_space(space)
        restored = reopened.read_text_snapshot(space, "conv/blocks.json")
        assert json.loads(restored.content) == updated

        after_restart = {**updated, "b5": chunk}
        reopened.write_text(
            space, "conv/blocks.json", wire(**after_restart),
            expect_version=restored.version, blocks=True,
        )
        assert json.loads(reopened.read_text(space, "conv/blocks.json")[0]) == after_restart
    finally:
        reopened.close_effects()


def test_block_map_enforces_per_entry_cap_and_retains_plain_text_limit():
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    space = fs.create_space("caps").space_id

    exact_key = "k" * 64
    exact_val = "v" * (ORGFS_TEXT_MAX - len(exact_key.encode("utf-8")))
    fs.write_text(space, "exact", wire(**{exact_key: exact_val}), create_only=True, blocks=True)
    assert json.loads(fs.read_text(space, "exact")[0]) == {exact_key: exact_val}

    with pytest.raises(OrgFsError) as oversized_val:
        fs.write_text(space, "too-big-val", wire(a="x" * (ORGFS_TEXT_MAX + 1)), create_only=True, blocks=True)
    assert oversized_val.value.code == "too-large"
    assert oversized_val.value.details == {"maxBytes": ORGFS_TEXT_MAX, "use": "blob"}

    combined_key = "k" * 100
    combined_val = "v" * (ORGFS_TEXT_MAX - 50)
    with pytest.raises(OrgFsError) as oversized_combined:
        fs.write_text(space, "too-big-combined", wire(**{combined_key: combined_val}), create_only=True, blocks=True)
    assert oversized_combined.value.code == "too-large"
    assert oversized_combined.value.details == {"maxBytes": ORGFS_TEXT_MAX, "use": "blob"}

    utf8_key = "键" * 10
    utf8_val = "a" * (ORGFS_TEXT_MAX - len(utf8_key.encode("utf-8")) + 1)
    with pytest.raises(OrgFsError) as oversized_utf8:
        fs.write_text(space, "too-big-utf8", wire(**{utf8_key: utf8_val}), create_only=True, blocks=True)
    assert oversized_utf8.value.code == "too-large"

    with pytest.raises(OrgFsError) as plain_too_big:
        fs.write_text(space, "plain.txt", "x" * (ORGFS_TEXT_MAX + 1))
    assert plain_too_big.value.code == "too-large"
    assert plain_too_big.value.details == {"maxBytes": ORGFS_TEXT_MAX, "use": "blob"}

    for bad in ("[]", "{}", '{"": "x"}', '{"a": 1}', '{"a": null}', '{"a": {"nested": "x"}}'):
        with pytest.raises(OrgFsError) as bad_err:
            fs.write_text(space, "bad", bad, create_only=True, blocks=True)
        assert bad_err.value.code == "invalid-argument"


def test_multi_replica_local_orgfs_merges_large_block_map_over_text_max():
    chunk = "r" * 1_600_000
    alice = Node("user:alice", "node-alice")
    bob = None
    try:
        space_id = alice.fs.create_space("large-merge").space_id
        alice.fs.invite(space_id, "user:bob", "rw")
        base_blocks = {"b1": chunk, "b2": chunk}
        alice.fs.write_text(space_id, "blocks.json", wire(**base_blocks), create_only=True, blocks=True)
        doc_id = doc_id_of(alice.fs, space_id, "blocks.json")

        bob = clone_node(alice, space_id, "user:bob", "node-bob")
        alice_snap = alice.fs.read_text_snapshot(space_id, "blocks.json")
        bob_snap = bob.fs.read_text_snapshot(space_id, "blocks.json")

        alice_blocks = {**base_blocks, "b3": chunk}
        bob_blocks = {**base_blocks, "b4": chunk}
        assert len(wire(**alice_blocks).encode("utf-8")) > ORGFS_TEXT_MAX
        alice.fs.write_text(space_id, "blocks.json", wire(**alice_blocks), expect_version=alice_snap.version, blocks=True)
        bob.fs.write_text(space_id, "blocks.json", wire(**bob_blocks), expect_version=bob_snap.version, blocks=True)

        alice_host = alice.fs.sync_host(space_id)
        bob_host = bob.fs.sync_host(space_id)
        for target_doc in (doc_id, "tree"):
            a_up = alice_host.read_update(target_doc, EMPTY)
            b_up = bob_host.read_update(target_doc, EMPTY)
            assert a_up is not None and b_up is not None
            assert bob_host.apply_remote(target_doc, a_up[0], a_up[1], "node-alice") == Accepted()
            assert alice_host.apply_remote(target_doc, b_up[0], b_up[1], "node-bob") == Accepted()

        expected = {**base_blocks, "b3": chunk, "b4": chunk}
        assert json.loads(alice.fs.read_text(space_id, "blocks.json")[0]) == expected
        assert json.loads(bob.fs.read_text(space_id, "blocks.json")[0]) == expected
    finally:
        alice.close()
        if bob is not None:
            bob.close()


@pytest.mark.parametrize("atomic", [True, False])
def test_atomic_json_and_regular_blocks_keep_their_local_kind(atomic):
    node = Node("user:alice", "node-alice")
    try:
        fs = node.fs
        space = fs.create_space("kinds").space_id
        initial = wire(one="text")
        fs.write_text(space, "row", initial, create_only=True, atomic_json=atomic, blocks=not atomic)
        snapshot = fs.read_text_snapshot(space, "row")
        with pytest.raises(OrgFsError) as rejected:
            fs.write_text(
                space, "row", wire(one="wrong"), expect_version=snapshot.version,
                atomic_json=not atomic, blocks=atomic,
            )
        assert rejected.value.code == "invalid-argument"
        assert rejected.value.message == "document kind mismatch"
        assert fs.read_text_snapshot(space, "row") == snapshot
        fs.write_text(
            space, "row", wire(one="right"), expect_version=snapshot.version,
            atomic_json=atomic, blocks=not atomic,
        )
        assert fs.read_text(space, "row")[0] == wire(one="right")
    finally:
        node.close()

@pytest.mark.parametrize("initial", ["", wire(clock="0")])
def test_atomic_json_rejects_stale_text_merge(initial):
    node = Node("user:alice", "node-alice")
    try:
        fs = node.fs
        space = fs.create_space("stale").space_id
        fs.write_text(space, "row", initial, atomic_json=bool(initial))
        _, base = fs.read_text(space, "row")
        first = fs.write_text(space, "row", wire(clock="1"), base_version=base, atomic_json=True)
        with pytest.raises(OrgFsError) as rejected:
            fs.write_text(space, "row", wire(clock="2"), base_version=base, atomic_json=True)
        assert rejected.value.code == "stale-write"
        assert fs.read_text(space, "row") == (wire(clock="1"), first.version)
    finally:
        node.close()


def test_same_bytes_move_device_text_to_atomic_json():
    node = Node("user:alice", "node-alice")
    try:
        fs = node.fs
        space = fs.create_space("same").space_id
        body = wire(clock="0")
        original = fs.write_text(space, "row", body)
        migrated = fs.write_text(space, "row", body, expect_version=original.version, atomic_json=True)
        with pytest.raises(OrgFsError, match="invalid-argument"):
            fs.write_text(space, "row", "not a device")
        assert fs.read_text(space, "row") == (body, migrated.version)
        again = fs.write_text(space, "row", body, expect_version=migrated.version, atomic_json=True)
        assert again.version == migrated.version
    finally:
        node.close()


def test_concurrent_device_updates_keep_one_complete_object_after_replay_and_reopen():
    seed = _ContentDocument(client_id=1)
    seed.set(wire(at="2026-10-19T05:52:31.000000Z", generation=1), atomic_json=True)
    peers = [_ContentDocument(client_id=i, update=seed.export()) for i in (2, 3)]
    versions = [wire(at="2026-10-19T05:52:31.793458Z", generation=2),
                wire(at="2026-10-19T05:52:31.438541Z", generation=3)]
    for peer, version in zip(peers, versions, strict=True):
        peer.set(version, atomic_json=True)
    updates = [peer.export() for peer in reversed(peers)]
    for peer, other in zip(peers, updates, strict=True):
        peer.update(other)
        peer.update(other)
        assert peer.value() in versions
        assert _ContentDocument(update=peer.export()).value() == peer.value()
        assert StagedDoc("content", peer.export()).materialize().text == peer.value()
    assert peers[0].value() == peers[1].value()
