import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs, MemoryStores
from mobe.core.edge.adapters.storage.replicated_spaces.state.files import FileStateStore


OWNER = "user:space-owner"
MEMBER = "user:space-member"


@pytest.fixture(params=["memory", "file"])
def replica(request, tmp_path):
    if request.param == "memory":
        stores = MemoryStores()
    else:
        def stores(space_id, create):
            return FileStateStore.open(tmp_path / space_id, create=create)

    facades = []

    def open_replica(author=OWNER, **kwargs):
        fs = LocalOrgFs(author=author, store_factory=stores, **kwargs)
        facades.append(fs)
        return fs

    yield open_replica
    for fs in reversed(facades):
        fs.close_effects()


def test_members_and_revision_cover_mode_removal_and_rejoin(replica):
    fs = replica()
    space_id = fs.create_space("notes").space_id
    initial = fs.read_space_members(space_id)
    fs.invite(space_id, MEMBER, "rw")
    joined = fs.read_space_members(space_id)
    fs.invite(space_id, MEMBER, "ro")
    downgraded = fs.read_space_members(space_id)
    fs.invite(space_id, MEMBER, "rw")
    promoted = fs.read_space_members(space_id)
    fs.remove_member(space_id, MEMBER)
    removed = fs.read_space_members(space_id)
    fs.invite(space_id, MEMBER, "ro")
    rejoined = fs.read_space_members(space_id)

    assert len({s.revision for s in (initial, joined, downgraded, promoted, removed, rejoined)}) == 6
    assert joined.rows == promoted.rows

    def member(snapshot):
        return next(row for row in snapshot.rows if row.principal == MEMBER)

    assert member(downgraded).mode == "ro"
    assert member(downgraded).added_at == member(joined).added_at
    assert member(removed).removed_at
    assert member(rejoined).removed_at is None
    assert member(rejoined).added_at != member(joined).added_at
    fs.write_text(space_id, "note", "ordinary content")
    assert fs.read_space_members(space_id) == rejoined
    fs.update_space_meta(space_id, {"test": True})
    meta_changed = fs.read_space_members(space_id)
    assert meta_changed.rows == rejoined.rows
    assert meta_changed.revision != rejoined.revision

    fs.close_effects()
    reopened = replica()
    reopened.load_space(space_id)
    assert reopened.read_space_members(space_id) == meta_changed
