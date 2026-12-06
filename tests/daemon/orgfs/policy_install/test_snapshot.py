from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs, MemoryStores
from mobe.core.runtime.ports import SpaceAdmissionSnapshot
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps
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


def _policy(fs, space_id, version, members):
    snapshot = fs.read_space_members(space_id)
    return SpaceAdmissionSnapshot(space_id, OWNER, version, snapshot.revision, members)


def test_complete_install_is_cas_and_only_one_writer_wins(replica):
    fs = replica()
    space_id = fs.create_space("notes").space_id
    fs.invite(space_id, MEMBER)
    first = _policy(fs, space_id, 1, ((OWNER, "rw"), (MEMBER, "ro")))
    assert fs.read_admission_snapshot(space_id) is None
    assert fs.install_admission_snapshot(space_id, first, expected_version=None).digest == first.digest
    candidates = (
        _policy(fs, space_id, 2, ((OWNER, "rw"),)),
        _policy(fs, space_id, 2, ((OWNER, "rw"), (MEMBER, "rw"))),
    )
    start = Barrier(len(candidates))

    def install(candidate):
        start.wait(timeout=5)
        try:
            return fs.install_admission_snapshot(space_id, candidate, expected_version=1)
        except OrgFsError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(install, candidates))
    assert results.count("stale-write") == 1
    detail = fs.read_admission_snapshot(space_id)
    assert detail in candidates
    assert detail in results
    assert detail.digest in {candidate.digest for candidate in candidates}

    fs.close_effects()
    reopened = replica()
    reopened.load_space(space_id)
    assert reopened.read_admission_snapshot(space_id) == detail
    assert reopened.read_admission_snapshot(space_id).digest == detail.digest


def test_install_cannot_widen_committed_membership_or_replace_control_owner(replica):
    fs = replica()
    space_id = fs.create_space("notes").space_id
    fs.invite(space_id, MEMBER, "ro")
    good = _policy(fs, space_id, 1, ((OWNER, "rw"), (MEMBER, "ro")))
    with pytest.raises(OrgFsError, match="not-a-member"):
        fs.install_admission_snapshot(
            space_id, replace(good, members=((OWNER, "rw"), (MEMBER, "rw"))), expected_version=None
        )
    with pytest.raises(OrgFsError, match="not-owner"):
        fs.install_admission_snapshot(space_id, replace(good, owner=MEMBER), expected_version=None)
    assert fs.read_admission_snapshot(space_id) is None
    fs.invite(space_id, MEMBER)
    with pytest.raises(OrgFsError, match="stale-write"):
        fs.install_admission_snapshot(space_id, good, expected_version=None)
    assert fs.read_admission_snapshot(space_id) is None


@pytest.mark.parametrize("fault,new_visible", [("admission.rename", False), ("admission.fsync-dir", True)])
def test_file_fault_reopens_with_complete_old_or_new_snapshot(tmp_path, fault, new_visible):
    class Fault(FileOps):
        armed = False

        def before(self, step):
            if self.armed and step == fault:
                self.armed = False
                raise OSError("injected snapshot failure")

    ops = Fault()

    def store(space_id, create):
        return FileStateStore.open(tmp_path / space_id, create=create, ops=ops)

    fs = LocalOrgFs(author=OWNER, store_factory=store)
    try:
        space_id = fs.create_space("notes").space_id
        fs.invite(space_id, MEMBER)
        old = _policy(fs, space_id, 1, ((OWNER, "rw"), (MEMBER, "rw")))
        new = _policy(fs, space_id, 2, ((OWNER, "rw"),))
        fs.install_admission_snapshot(space_id, old, expected_version=None)
        ops.armed = True
        with pytest.raises(OrgFsError, match="unavailable"):
            fs.install_admission_snapshot(space_id, new, expected_version=1)
        expected = new if new_visible else old
        assert fs.read_admission_snapshot(space_id) == expected
    finally:
        fs.close_effects()
    reopened = LocalOrgFs(author=OWNER, store_factory=store)
    try:
        reopened.load_space(space_id)
        readback = reopened.read_admission_snapshot(space_id)
        assert (readback.version, readback.digest) == (expected.version, expected.digest)
    finally:
        reopened.close_effects()
