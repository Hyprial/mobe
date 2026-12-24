"""Purge a known space whose data is missing, empty or only an unfinished join."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event, RLock
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.state import layout
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.known_spaces.support import (
    OWNER, PAYLOAD, catalog, damage, inventory, seed_inventory, unreadable_list, writer,
)
from tests.daemon.orgfs.lifecycle.test_shared_blob_reclamation import _join, peers as peers
from tests.daemon.orgfs.runtime_state.support import eventually, reclaim_until, snapshot

PURGE = "mobe.core.edge.adapters.storage.replicated_spaces.composition.space_purge"


def purged(space_id):
    return {"spaceId": space_id, "purged": True, "localOnly": True}


def lose(home, runtime, shape="missing", *, count=1):
    """Return a runtime that refuses ``count`` listed spaces without content, their ids and a healthy space."""
    first = runtime(home)
    healthy = first.facade.create_space("healthy").space_id
    lost = [first.facade.create_space(f"lost {index}").space_id for index in range(count)]
    first.close()
    seed_inventory(home, healthy, *lost)
    for space_id in lost:
        damage(home / "orgfs" / "spaces" / space_id, shape)
    node = runtime(home)
    assert all(node.facade.has_refused_space(space_id) for space_id in lost)
    return node, lost, healthy


@pytest.mark.parametrize("shape", ["missing", "empty", "marked-no-writes"])
def test_a_lost_space_is_purged_and_can_be_created_again(tmp_path, runtime, shape):
    home = tmp_path / "home"
    node, (lost,), healthy = lose(home, runtime, shape)
    with pytest.raises(OrgFsError) as refused:
        node.facade.space_meta(lost)
    if shape != "marked-no-writes":
        assert f"mobe org fs purge run {lost}" in refused.value.message
    config = home / "orgfs" / "checkouts.json"
    config.write_text(json.dumps({"schemaVersion": 1, "spaces": [lost]}), encoding="utf-8")
    assert node.purge_space(lost) == purged(lost)
    assert inventory(home) == {healthy}
    assert not (home / "orgfs" / "spaces" / lost).exists()
    assert lost not in json.loads(config.read_text(encoding="utf-8"))["spaces"]
    assert not node.facade.has_refused_space(lost)
    assert not node._intent_path(lost).exists()
    assert node.purge_space(lost)["purged"] is False
    assert node.facade.create_space("again", space_id=lost).space_id == lost


def test_a_space_that_only_waits_for_registration_is_purged(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    lost = str(uuid4())
    with writer(home), node.facade._lock:
        node._known_spaces.pending.add(lost)
    assert node.purge_space(lost) == purged(lost)
    assert lost not in node._known_spaces.pending and lost not in inventory(home)


def test_content_is_deleted_again_after_the_lost_space_is_purged(tmp_path, runtime):
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    kept = first.facade.write_bytes(case.sibling, "kept.bin", b"kept bytes").blob_hash
    first.blobs.release(case.sibling, kept)
    case.queue(first)
    first.blobs.queue_reclaims(None, (kept,))
    first.close()
    seed_inventory(home, case.space_id, case.sibling)
    damage(case.directory, "missing")
    node = runtime(home)
    node._maintain_spaces(0)
    assert case.content.is_file()
    assert node.purge_space(case.space_id) == purged(case.space_id)
    reclaim_until(node, lambda: not case.content.exists(), attempt=lambda: node._maintain_spaces(0))
    reclaim_until(node, lambda: node.blobs.pending_reclaim_count() == 0, attempt=lambda: node._maintain_spaces(0))
    assert node.facade.read_bytes(case.sibling, "kept.bin") == b"kept bytes"
    case.assert_sibling_available(node)


@pytest.mark.parametrize("shape", ["missing", "empty"])
def test_a_directory_put_back_before_the_purge_is_kept(tmp_path, runtime, monkeypatch, shape):
    """The daemon still refuses the space, but the check before the removal sees the content."""
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    first.close()
    seed_inventory(home, case.space_id)
    away = case.directory.rename(tmp_path / "away")
    if shape == "empty":
        case.directory.mkdir()
    node = runtime(home)
    before = snapshot(away)
    wait = node._wait_for_space_lifecycle

    def restore(space_id):
        wait(space_id)
        if shape == "empty":
            case.directory.rmdir()
        away.rename(case.directory)

    monkeypatch.setattr(node, "_wait_for_space_lifecycle", restore)
    with pytest.raises(OrgFsError):
        node.purge_space(case.space_id)
    assert snapshot(case.directory) == before
    assert case.space_id in inventory(home)
    assert case.space_id not in node._purging_spaces
    node.close()
    assert runtime(home).facade.read_bytes(case.space_id, "shared.bin") == PAYLOAD


def test_a_busy_ledger_leaves_the_lost_space_listed_and_the_purge_can_be_repeated(tmp_path, runtime):
    home = tmp_path / "home"
    node, (lost,), healthy = lose(home, runtime, "empty")
    config = home / "orgfs" / "checkouts.json"
    config.write_text(json.dumps({"schemaVersion": 1, "spaces": [lost]}), encoding="utf-8")
    node.blobs._store._db.execute("PRAGMA busy_timeout=0")
    with writer(home), pytest.raises(OrgFsError) as refused:
        node.purge_space(lost)
    assert json.loads(config.read_text(encoding="utf-8"))["spaces"] == [lost]
    assert (refused.value.code, refused.value.details["resumable"]) == ("space-purge-incomplete", False)
    assert lost in inventory(home) and node.facade.has_refused_space(lost)
    assert lost not in node._purging_spaces
    assert node.purge_space(lost) == purged(lost)
    assert inventory(home) == {healthy}


def test_a_checkout_record_that_cannot_be_written_does_not_undo_the_purge(tmp_path, runtime, monkeypatch):
    """The record names the space again at the next start, and the purge can be repeated."""
    home = tmp_path / "home"
    node, (lost,), healthy = lose(home, runtime)
    config = home / "orgfs" / "checkouts.json"
    config.write_text(json.dumps({"schemaVersion": 1, "spaces": [lost]}), encoding="utf-8")

    def fail():
        raise OSError("injected checkout record failure")

    with monkeypatch.context() as fault:
        fault.setattr(node, "_write_checkout_config", fail)
        assert node.purge_space(lost) == purged(lost)
    assert inventory(home) == {healthy} and not node.facade.has_refused_space(lost)
    node.close()
    node = runtime(home)
    assert node.facade.has_refused_space(lost)
    assert node.purge_space(lost) == purged(lost)
    assert json.loads(config.read_text(encoding="utf-8"))["spaces"] == []


def test_files_that_arrive_after_the_check_of_an_empty_directory_are_kept(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node, (lost,), _ = lose(home, runtime, "empty")
    directory = home / "orgfs" / "spaces" / lost
    check = layout.has_document_payload

    def check_then_restore(path):
        found = check(path)
        if path == directory:
            (path / "restored").write_bytes(b"put back")
        return found

    monkeypatch.setattr(f"{PURGE}.unloaded.has_document_payload", check_then_restore)
    with pytest.raises(OrgFsError):
        node.purge_space(lost)
    assert snapshot(directory) == {"restored": b"put back"}
    assert lost in inventory(home) and node.facade.has_refused_space(lost)


def test_files_that_arrive_in_the_old_replica_directory_are_kept(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node, (lost,), _ = lose(home, runtime, "empty")
    replica = home / "orgfs" / "replica" / lost
    replica.mkdir(parents=True)
    remove = node._remove_fenced_tree

    def restore_then_remove(fence, *args, **kwargs):
        if fence.path == replica:
            (replica / "restored").write_bytes(b"put back")
        remove(fence, *args, **kwargs)

    monkeypatch.setattr(node, "_remove_fenced_tree", restore_then_remove)
    with pytest.raises(OrgFsError):
        node.purge_space(lost)
    assert snapshot(replica) == {"restored": b"put back"}
    assert lost in inventory(home)


@pytest.mark.parametrize("parent", ["spaces", "replica"])
def test_a_directory_put_back_during_the_last_cleanup_stays_listed(tmp_path, runtime, monkeypatch, parent):
    home = tmp_path / "home"
    node, (lost,), _ = lose(home, runtime)
    directory = home / "orgfs" / parent / lost
    clear = node._clear_refused_purge_guard

    def clear_then_restore(space_id):
        clear(space_id)
        directory.mkdir(parents=True)

    monkeypatch.setattr(node, "_clear_refused_purge_guard", clear_then_restore)
    with pytest.raises(OrgFsError) as refused:
        node.purge_space(lost)
    assert refused.value.details["reason"] == "refusal-no-longer-matches"
    assert directory.is_dir() and lost in inventory(home) and node.facade.has_refused_space(lost)


@pytest.mark.parametrize("layout", ["other-version", "not-json", "directory"])
def test_a_directory_with_an_unknown_layout_is_not_taken_for_a_lost_space(tmp_path, runtime, layout):
    home = tmp_path / "home"
    node, (lost,), _ = lose(home, runtime)
    file = home / "orgfs" / "spaces" / lost / "space.json"
    file.parent.mkdir()
    if layout == "directory":
        file.mkdir()
        (file / "kept").write_bytes(b"kept")
    else:
        file.write_bytes(b'{"layoutVersion":99}' if layout == "other-version" else b"not json")
    before = snapshot(file.parent)
    assert node._purge_lost_space(lost) is False
    with pytest.raises(OrgFsError):
        node.purge_space(lost)
    assert snapshot(file.parent) == before and lost in inventory(home)


@pytest.mark.parametrize("case", ["kept-marker", "interrupted-rejoin"])
def test_an_unfinished_join_that_may_hold_content_is_kept(tmp_path, runtime, case):
    home = tmp_path / "home"
    first = runtime(home)
    space_id = first.facade.create_space("joined").space_id
    first.close()
    seed_inventory(home, space_id)
    directory = home / "orgfs" / "spaces" / space_id
    damage(directory, "marked" if case == "interrupted-rejoin" else "marked-no-writes")
    if case == "kept-marker":
        directory.with_name(f".join-kept-{space_id}").write_text("{}", encoding="utf-8")
    node = runtime(home)
    with pytest.raises(OrgFsError):
        node.purge_space(space_id)
    assert directory.is_dir() and space_id in inventory(home)


@pytest.mark.parametrize("name", ["restored", ".join.pending.abcd1234.tmp", None])
def test_an_unfinished_join_with_an_unknown_file_is_kept(tmp_path, runtime, name):
    """A complete foreign catalog beside the marker holds no local writes, but the file may be the user's own."""
    home = tmp_path / "home"
    remote = runtime(home, author="user:remote")
    space_id = remote.facade.create_space("foreign").space_id
    remote.close()
    seed_inventory(home, space_id)
    directory = home / "orgfs" / "spaces" / space_id
    damage(directory, "marked")
    if name is not None:
        (directory / name).write_bytes(b"put here")
    before = snapshot(directory)
    node = runtime(home)
    if name == "restored":
        with pytest.raises(OrgFsError):
            node.purge_space(space_id)
        assert snapshot(directory) == before and space_id in inventory(home)
    else:
        assert node.purge_space(space_id) == purged(space_id)
        assert not directory.exists() and space_id not in inventory(home)


def test_a_second_purge_keeps_the_block_of_an_ordinary_one(tmp_path, runtime):
    """The ID of an ordinary purge stays blocked until the next start, also if it was registered again late."""
    home = tmp_path / "home"
    node = runtime(home)
    space_id = node.facade.create_space("target").space_id
    assert node.purge_space(space_id) == purged(space_id)
    seed_inventory(home, space_id)
    assert node.purge_space(space_id) == purged(space_id)
    assert space_id not in inventory(home)
    with pytest.raises(OrgFsError, match="pending or undergoing local purge"):
        node.facade.create_space("again", space_id=space_id)
    node.close()
    assert runtime(home).facade.create_space("again", space_id=space_id).space_id == space_id


def test_a_missing_space_is_not_called_absent_when_no_list_was_ever_read(tmp_path, runtime):
    home = tmp_path / "home"
    runtime(home).close()
    lost = str(uuid4())
    seed_inventory(home, lost)
    with unreadable_list(home):
        node = runtime(home)
        with pytest.raises(OrgFsError) as refused:
            node.purge_space(lost)
    assert (refused.value.code, refused.value.details["reason"]) == ("unavailable", "space-inventory-unavailable")
    assert lost in inventory(home)


def test_a_lost_space_can_be_joined_again_in_the_same_run(peers):
    source = peers.add("source", "user:source")
    member = peers.add("member", OWNER)
    space_id = source.fs.create_space("shared").space_id
    source.fs.write_text(space_id, "original.md", "authoritative content")
    _join(source, member, space_id)
    member.close()
    seed_inventory(member.state_dir, space_id)
    damage(member.spaces_root / space_id, "missing")
    node = member.reopen()
    assert node.facade.has_refused_space(space_id)
    assert node.purge_space(space_id) == purged(space_id)
    member.fs.join(space_id)

    def read_content():
        member.sync(space_id).sync_from(source.node_id)
        assert member.fs.read_text(space_id, "original.md")[0] == "authoritative content"

    eventually(read_content)
    reclaim_until(node, lambda: space_id in inventory(member.state_dir), attempt=lambda: node._maintain_spaces(0))


def begin_listed_join(home, node):
    """Begin a join of a new ID, which another process puts on the list only afterwards."""
    space_id = str(uuid4())
    node.facade.begin_join(space_id)
    seed_inventory(home, space_id)
    directory = home / "orgfs" / "spaces" / space_id
    assert directory.is_dir()
    return space_id, directory


def refuse_as_busy(node, space_id):
    with pytest.raises(OrgFsError) as refused:
        node.purge_space(space_id)
    assert (refused.value.code, refused.value.details["reason"]) == ("space-purge-refused", "space-busy")
    assert "Try again" in refused.value.message
    assert space_id not in node._purging_spaces


def test_a_space_that_is_joining_is_not_taken_for_a_lost_one(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    space_id, directory = begin_listed_join(home, node)
    before = snapshot(directory)
    refuse_as_busy(node, space_id)
    assert snapshot(directory) == before and space_id in inventory(home)
    assert space_id in node.facade._spaces


def test_a_lost_space_waits_for_the_cleanup_of_a_join(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    space_id, directory = begin_listed_join(home, node)
    cleaning, proceed = Event(), Event()

    def hold(_space_id):
        cleaning.set()
        assert proceed.wait(10)

    monkeypatch.setattr(node.facade, "_store_discard", hold)
    with ThreadPoolExecutor(max_workers=1) as pool:
        abandoning = pool.submit(node.facade.abandon_join, space_id)
        try:
            assert cleaning.wait(5)
            assert space_id not in node.facade._spaces
            refuse_as_busy(node, space_id)
            assert directory.is_dir() and space_id in inventory(home)
        finally:
            proceed.set()
        abandoning.result(timeout=5)
    assert node.facade._await_abandon_join(space_id)
    assert node.purge_space(space_id) == purged(space_id)
    assert not directory.exists() and space_id not in inventory(home)


@pytest.mark.parametrize("lock", ["taken", "replaced"])
def test_a_busy_space_is_named_as_busy(tmp_path, runtime, monkeypatch, lock):
    home = tmp_path / "home"
    node, (lost,), _ = lose(home, runtime, "empty")
    with monkeypatch.context() as fault, ThreadPoolExecutor(max_workers=1) as pool:
        if lock == "replaced":
            fault.setattr(node.facade, "_space_lock", lambda _space_id: RLock())
            refuse_as_busy(node, lost)
        else:
            held = node.facade._space_lock(lost)
            pool.submit(held.acquire).result(timeout=5)
            try:
                refuse_as_busy(node, lost)
            finally:
                pool.submit(held.release).result(timeout=5)
    assert lost in inventory(home) and (home / "orgfs" / "spaces" / lost).is_dir()
    assert node.purge_space(lost) == purged(lost)
