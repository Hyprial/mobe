"""Which spaces reach the known-space ledger, and how a listed but lost space is protected."""

from contextlib import closing, nullcontext
import json
import sqlite3
from threading import Event
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import has_creation_payload, join_has_local_writes
from mobe.core.edge.adapters.storage.replicated_spaces.storage import blob_authority
from mobe.core.edge.adapters.storage.replicated_spaces.storage.known_spaces import read_known_spaces
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.known_spaces.support import (
    PAYLOAD, catalog, damage, inventory, ledger_file, observe_reclaim, seed_inventory, unreadable_list,
)
from tests.daemon.orgfs.runtime_state.support import reclaim_until


def settle(node, home, expected):
    """Wait for the write first: before the first one ends, there may be no table to read."""
    reclaim_until(
        node, lambda: not node._known_spaces.pending and inventory(home) == expected,
        attempt=lambda: node._maintain_spaces(0),
    )


def test_a_registered_space_is_not_written_again_by_every_maintenance(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    settle(node, home, {node.facade.create_space(name).space_id for name in ("one", "two")})
    writes = []
    call = node.blobs._call

    def counted(operation):
        if isinstance(operation, blob_authority._RegisterKnownSpaces):
            writes.append(operation.space_ids)
        return call(operation)

    monkeypatch.setattr(node.blobs, "_call", counted)
    for _ in range(3):
        node._maintain_spaces(0)
    assert writes == []


@pytest.mark.parametrize("write", ["not-accepted", "failed"])
def test_a_space_that_was_not_yet_listed_at_the_stop_is_listed_by_the_next_start(tmp_path, runtime, monkeypatch, write):
    """The runtime closes before the ID is on disk; the directory is intact, so the next start opens and lists it."""
    home = tmp_path / "home"
    first = runtime(home)
    reclaim_until(first, lambda: first._known_spaces._write is None, attempt=first._register_spaces)
    call, attempts = first.blobs._call, []

    def not_accepted(operation):
        if isinstance(operation, blob_authority._RegisterKnownSpaces):
            attempts.append(operation.space_ids)
            return None
        return call(operation)

    def failed(space_ids):
        attempts.append(space_ids)
        raise sqlite3.OperationalError("injected failure to write the list")

    if write == "not-accepted":
        monkeypatch.setattr(first.blobs, "_call", not_accepted)
    else:
        monkeypatch.setattr(first.blobs._store, "_register_known_spaces", failed)
    case = catalog(home, first)
    case.queue(first)
    reclaim_until(first, lambda: any(case.space_id in ids for ids in attempts), attempt=first._register_spaces)
    assert first._known_spaces.pending == {case.space_id, case.sibling}
    first.close()
    assert read_known_spaces(ledger_file(home), 1.0) == frozenset()
    assert case.directory.is_dir()

    second = runtime(home)
    settle(second, home, {case.space_id, case.sibling})
    observe_reclaim(second, case.content, maintenance=True)
    assert second.blobs.pending_reclaim_count() == 0
    assert case.content.is_file()
    assert second.facade.read_bytes(case.space_id, "shared.bin") == PAYLOAD


def test_a_creation_that_was_rolled_back_is_not_registered(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    kept = node.facade.create_space("kept").space_id
    sid = str(uuid4())

    def refuse(*_args):
        raise OSError("injected failure before the first save")

    with monkeypatch.context() as patch:
        patch.setattr(node.facade, "_commit_many", refuse)
        with pytest.raises(OSError, match="injected"):
            node.facade.create_space("lost", space_id=sid)
    settle(node, home, {kept})
    assert node.facade.create_space("lost", space_id=sid).space_id == sid
    settle(node, home, {kept, sid})


def test_an_unfinished_space_whose_removal_failed_is_not_registered(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    first.close()
    seed_inventory(home, replace=True)
    damage(case.directory, "empty")

    def refuse(*_args):
        raise OSError("injected discard failure")

    with monkeypatch.context() as patch:
        patch.setattr(OrgFsRuntime, "_discard_space_directory", refuse)
        node = runtime(home)
    assert node.facade.has_refused_space(case.space_id)
    settle(node, home, {case.sibling})


def _allocate(node, operation, sid):
    if operation == "create":
        node.facade.create_space("again", space_id=sid)
    else:
        node.join(sid)


@pytest.mark.parametrize("operation", ["create", "join", "join-offline"])
@pytest.mark.parametrize("shape", ["missing", "empty", "empty-v3", "marked-no-writes"])
@pytest.mark.parametrize("known", ["listed", "pending", "unreadable"])
def test_a_known_id_without_content_is_not_reused_while_running(tmp_path, runtime, monkeypatch, known, shape, operation):
    """The refusal comes before anything is removed from or written to the directory."""
    home = tmp_path / "home"
    node = runtime(home)
    sid = str(uuid4())
    root = home / "orgfs" / "spaces"
    if shape == "empty-v3":
        node._close_unloaded_store(node._open_store(sid, True))
    elif shape != "missing":
        (root / sid).mkdir(parents=True)
    if shape == "marked-no-writes":
        (root / sid / "join.pending").write_text("{}", encoding="utf-8")
    seed_inventory(home, *([sid] if known == "listed" else []))
    with node.facade._lock:
        if known == "pending":
            node._known_spaces.pending.add(sid)
        elif known == "unreadable":
            node._known_space_ids = {sid}
    before = sorted(root.rglob("*"))
    monkeypatch.setattr(node, "_holder_candidates", lambda: () if operation == "join-offline" else ("node-other",))
    with unreadable_list(home) if known == "unreadable" else nullcontext(), pytest.raises(OrgFsError) as refused:
        _allocate(node, operation, sid)
    unfinished = shape == "marked-no-writes" and operation == "create"
    reason = "join-incomplete" if unfinished else "space-inventory-unavailable"
    assert (refused.value.code, refused.value.details["reason"]) == ("unavailable", reason)
    assert sorted(root.rglob("*")) == before
    assert (root / sid).exists() == (shape != "missing")


@pytest.mark.parametrize("operation", ["create", "join"])
def test_a_registration_that_completes_during_the_check_still_protects_the_id(
    tmp_path, runtime, monkeypatch, operation,
):
    """The ID leaves the waiting set for the list after the list was read.

    A creation is checked once. A join is checked again when its store is opened.
    """
    home = tmp_path / "home"
    node = runtime(home)
    sid = str(uuid4())
    write, read = node.blobs._store._register_known_spaces, node.blobs.known_space_ids
    started, proceed = Event(), Event()

    def hold(space_ids):
        if sid in space_ids:
            started.set()
            assert proceed.wait(10)
        return write(space_ids)

    def read_then_complete(**kwargs):
        before = read(**kwargs)
        proceed.set()
        with node.facade._lock:
            receipt = node._known_spaces._write
        if receipt is not None:
            assert receipt[1].done.wait(5)
            node._register_spaces()
        return before

    seed_inventory(home)
    monkeypatch.setattr(node.blobs._store, "_register_known_spaces", hold)
    monkeypatch.setattr(node, "_holder_candidates", lambda: ("node-other",))
    with node.facade._lock:
        node._known_spaces.pending.add(sid)
    try:
        reclaim_until(node, started.is_set, attempt=node._register_spaces)
        assert sid not in inventory(home)
        monkeypatch.setattr(node.blobs, "known_space_ids", read_then_complete)
        with pytest.raises(OrgFsError) as refused:
            _allocate(node, operation, sid)
    finally:
        proceed.set()
    assert refused.value.details.get("reason") == "space-inventory-unavailable"
    assert not (home / "orgfs" / "spaces" / sid).exists()
    settle(node, home, {sid})


@pytest.mark.parametrize("operation", ["create", "join"])
def test_an_id_registered_in_this_run_is_protected_when_the_list_becomes_unreadable(
    tmp_path, runtime, monkeypatch, operation,
):
    home = tmp_path / "home"
    node = runtime(home)
    sid = str(uuid4())
    node._register_spaces(sid)
    settle(node, home, {sid})
    monkeypatch.setattr(node, "_holder_candidates", lambda: ("node-other",))
    with unreadable_list(home), pytest.raises(OrgFsError) as refused:
        _allocate(node, operation, sid)
    assert refused.value.details.get("reason") == "space-inventory-unavailable"
    assert not (home / "orgfs" / "spaces" / sid).exists()


@pytest.mark.parametrize("operation", ["create", "join"])
def test_an_existing_directory_is_kept_when_the_list_becomes_unreadable(tmp_path, runtime, monkeypatch, operation):
    """Another runtime registered the space after this one had read the list."""
    home = tmp_path / "home"
    node = runtime(home)
    sid = str(uuid4())
    seed_inventory(home, sid)
    directory = home / "orgfs" / "spaces" / sid
    directory.mkdir(parents=True)
    monkeypatch.setattr(node, "_holder_candidates", lambda: ("node-other",))
    with unreadable_list(home), pytest.raises(OrgFsError) as refused:
        _allocate(node, operation, sid)
    assert refused.value.details.get("reason") == "space-inventory-unavailable"
    assert directory.is_dir() and not any(directory.iterdir())


def test_a_join_over_an_unfinished_one_with_remote_metadata_is_refused_first(tmp_path, runtime, monkeypatch):
    """Nothing about the listed space is forgotten before the refusal."""
    home = tmp_path / "home"
    first = runtime(home, author="user:remote")
    sid = first.facade.create_space("remote").space_id
    first.close()
    directory = home / "orgfs" / "spaces" / sid
    away = directory.rename(tmp_path / "away")
    seed_inventory(home, replace=True)
    node = runtime(home)
    away.rename(directory)
    (directory / "join.pending").write_text("{}", encoding="utf-8")
    seed_inventory(home, sid)
    assert not join_has_local_writes(directory, node.author)
    assert has_creation_payload(directory)
    before = {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}
    forgotten = []
    monkeypatch.setattr(node, "_forget_device_index", forgotten.append)
    monkeypatch.setattr(node, "_holder_candidates", lambda: ("node-other",))
    with pytest.raises(OrgFsError) as refused:
        node.join(sid)
    assert refused.value.details.get("reason") == "space-inventory-unavailable"
    assert forgotten == []
    assert {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("operation", ["create", "join"])
def test_an_existing_directory_is_kept_when_no_list_was_ever_read(tmp_path, runtime, monkeypatch, operation):
    home = tmp_path / "home"
    runtime(home).close()
    sid = str(uuid4())
    seed_inventory(home, sid)
    directory = home / "orgfs" / "spaces" / sid
    with unreadable_list(home):
        node = runtime(home)
        monkeypatch.setattr(node, "_holder_candidates", lambda: ("node-other",))
        directory.mkdir(parents=True)
        with pytest.raises(OrgFsError) as refused:
            _allocate(node, operation, sid)
        assert (refused.value.code, refused.value.details["reason"]) == ("unavailable", "space-inventory-unavailable")
        assert directory.is_dir() and not any(directory.iterdir())
        assert node.facade.create_space("no directory yet").space_id


@pytest.mark.parametrize("shape", ["missing", "empty"])
def test_a_lost_saved_checkout_is_refused_when_the_list_is_unreadable(tmp_path, runtime, shape):
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    first.close()
    seed_inventory(home, replace=True)
    damage(case.directory, shape)
    config = home / "orgfs" / "checkouts.json"
    config.write_text(json.dumps({"schemaVersion": 1, "spaces": [case.space_id]}), encoding="utf-8")
    with unreadable_list(home):
        node = runtime(home)
        assert node.facade.has_refused_space(case.space_id)
        with pytest.raises(OrgFsError):
            node.facade.create_space("again", space_id=case.space_id)
        assert case.directory.exists() == (shape == "empty")
        assert not node._known_spaces.complete
        case.assert_sibling_available(node)


def test_a_refused_join_leaves_a_directory_that_was_put_back(tmp_path, runtime, monkeypatch):
    """The user puts the directory back right after the refusal; it must open after a restart."""
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    first.close()
    away = case.directory.rename(tmp_path / "away")
    seed_inventory(home, replace=True)
    node = runtime(home)
    seed_inventory(home, case.space_id)
    refuse = node._refuse_lost_space

    def refuse_and_restore(space_id):
        refuse(space_id)
        if away.exists():
            away.rename(case.directory)

    monkeypatch.setattr(node, "_refuse_lost_space", refuse_and_restore)
    monkeypatch.setattr(node, "_holder_candidates", lambda: ("node-other",))
    with pytest.raises(OrgFsError) as refused:
        node.join(case.space_id)
    assert refused.value.details["reason"] == "space-inventory-unavailable"
    assert case.directory.is_dir() and not (case.directory / "join.pending").exists()
    node.close()
    assert runtime(home).facade.read_bytes(case.space_id, "shared.bin") == PAYLOAD


def test_a_join_that_begins_during_the_scan_is_not_registered(tmp_path, runtime, monkeypatch):
    """Another runtime writes the marker after the scan judged the directory and before it is loaded."""
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    first.close()
    seed_inventory(home, replace=True)
    open_entry = OrgFsRuntime._open_space_entry

    def mark_and_open(node, entry, **kwargs):
        if entry.path == case.directory:
            (entry.path / "join.pending").write_text("{}", encoding="utf-8")
        open_entry(node, entry, **kwargs)

    monkeypatch.setattr(OrgFsRuntime, "_open_space_entry", mark_and_open)
    node = runtime(home)
    assert node.facade._refused_spaces[case.space_id][1]["reason"] == "join-incomplete"
    settle(node, home, {case.sibling})
    assert case.directory.is_dir()


def test_an_empty_directory_named_by_a_saved_checkout_is_kept(tmp_path, runtime):
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    case.queue(first)
    first.close()
    seed_inventory(home, replace=True)
    damage(case.directory, "empty")
    config = home / "orgfs" / "checkouts.json"
    config.write_text(json.dumps({"schemaVersion": 1, "spaces": [case.space_id]}), encoding="utf-8")
    node = runtime(home)
    settle(node, home, {case.space_id, case.sibling})
    assert case.directory.is_dir() and case.content.is_file()
    assert node.facade.has_refused_space(case.space_id)


def test_an_unreadable_list_at_startup_pauses_deletion_until_a_restart(tmp_path, runtime):
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    unlisted = first.facade.create_space("unlisted").space_id
    ownerless = first.facade.create_space("ownerless").space_id
    first.facade.write_text(ownerless, "kept.md", "only copy")
    digest = first.blobs.put(case.sibling, b"unused bytes", reason="test")
    first.blobs.queue_reclaims(case.sibling, (digest,))
    unused = first.blobs._path(digest)
    first.close()
    leftover = case.directory.with_name(unlisted)
    for directory in (case.directory, leftover):
        damage(directory, "empty")
    damage(case.directory.with_name(ownerless), "unreadable")
    with closing(sqlite3.connect(ledger_file(home))) as db, db:
        db.execute("DROP TABLE IF EXISTS known_spaces")
        db.execute("CREATE TABLE known_spaces (unexpected TEXT PRIMARY KEY)")
    node = runtime(home)
    created = node.facade.create_space("created").space_id

    with closing(sqlite3.connect(ledger_file(home))) as db, db:
        db.execute("DROP TABLE known_spaces")
        db.execute("CREATE TABLE known_spaces (spaceId TEXT PRIMARY KEY NOT NULL)")
        db.execute("INSERT INTO known_spaces VALUES (?)", (case.space_id,))
    registered = {case.space_id, case.sibling, ownerless, created}
    settle(node, home, registered)
    node._maintain_spaces(0)
    assert not node._known_spaces.complete
    assert case.directory.is_dir() and leftover.is_dir() and unused.is_file()
    case.assert_sibling_available(node)
    node.close()

    restarted = runtime(home)
    settle(restarted, home, registered)
    assert restarted._known_spaces.complete
    assert case.directory.is_dir() and not leftover.exists()
    assert restarted.facade.has_refused_space(case.space_id) and not restarted.facade.has_refused_space(unlisted)
