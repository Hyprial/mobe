"""One ledger transaction forgets a removed space: its row, its references, its reclaim candidates."""

from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import BlobError
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.known_spaces.support import inventory, seed_inventory, unreadable_list, writer
from tests.daemon.orgfs.runtime_state.support import pending_reclaims, reclaim_until


def test_a_space_without_content_leaves_the_list(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    gone, kept = str(uuid4()), str(uuid4())
    seed_inventory(home, gone, kept)
    node._retire_known_space(gone)
    node._retire_known_space(gone)
    assert gone not in inventory(home)
    assert kept in inventory(home)


def test_a_retired_space_is_not_reported_as_lost(tmp_path, runtime):
    """The startup inventory uses its first list, so a purge replayed before it must change that list."""
    home = tmp_path / "home"
    runtime(home).close()
    gone, lost = str(uuid4()), str(uuid4())
    seed_inventory(home, gone, lost)
    node = runtime(home)
    node._retire_known_space(gone)
    with node.facade._lock:
        node.facade._refused_spaces.clear()
    node._complete_known_spaces()
    assert node.facade.has_refused_space(lost) and not node.facade.has_refused_space(gone)
    with unreadable_list(home):
        assert node.facade.create_space("again", space_id=gone).space_id == gone


def test_references_leave_with_the_row_and_become_candidates(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    gone, kept = str(uuid4()), str(uuid4())
    seed_inventory(home, gone, kept)
    shared = node.blobs.put(gone, b"shared bytes", reason="first")
    node.blobs.pin(gone, shared, "second")
    node.blobs.put(kept, b"shared bytes", reason="first")
    own = node.blobs.put(gone, b"own bytes", reason="first")
    other = node.blobs.put(kept, b"other bytes", reason="first")
    node._retire_known_space(gone)
    assert gone not in inventory(home)
    assert node.blobs.references(space_id=gone) == ()
    assert {digest for _space, digest, _reason in node.blobs.references(space_id=kept)} == {shared, other}
    assert set(pending_reclaims(node.blobs)) == {shared, own}
    assert node.blobs.pending_reclaim_count() == 2


@pytest.mark.parametrize("listed", [False, True], ids=["pending", "listed"])
def test_a_busy_ledger_keeps_the_space_known(tmp_path, runtime, listed):
    home = tmp_path / "home"
    node = runtime(home)
    sid = str(uuid4())
    seed_inventory(home, *([sid] if listed else []))
    digest = node.blobs.put(sid, b"own bytes", reason="first")
    node.blobs._store._db.execute("PRAGMA busy_timeout=0")
    with writer(home):
        with node.facade._lock:
            node._known_spaces.pending.add(sid)
        with pytest.raises(BlobError):
            node._retire_known_space(sid)
        with node.facade._lock:
            assert sid in node._known_spaces.pending
            assert sid in node._known_space_ids
    assert (sid in inventory(home)) is listed
    assert node.blobs.references(space_id=sid) == ((sid, digest, "first"),)
    node._retire_known_space(sid)
    assert sid not in inventory(home)
    assert sid not in node._known_spaces.pending
    assert sid not in node._known_space_ids
    assert node.blobs.references(space_id=sid) == ()


def test_reclaim_after_retirement_deletes_only_unshared_content(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    gone = str(uuid4())
    kept = node.facade.create_space("kept").space_id
    seed_inventory(home, gone)
    own = node.blobs.put(gone, b"own bytes", reason="first")
    referenced = node.blobs.put(gone, b"referenced bytes", reason="first")
    node.blobs.put(kept, b"referenced bytes", reason="first")
    listed = node.facade.write_bytes(kept, "listed.bin", b"listed bytes").blob_hash
    node.blobs.release(kept, listed)
    assert node.blobs.put(gone, b"listed bytes", reason="first") == listed
    node._retire_known_space(gone)
    reclaim_until(node, lambda: node.blobs.pending_reclaim_count() == 0, attempt=lambda: node._maintain_spaces(0))
    assert not node.blobs.contains(own)
    assert node.blobs.contains(referenced) and node.blobs.contains(listed)
    assert node.facade.read_bytes(kept, "listed.bin") == b"listed bytes"
