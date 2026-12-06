from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs, MemoryStores
from mobe.core.edge.adapters.storage.replicated_spaces.membership import Accepted, Pending, Rejected
from mobe.core.edge.adapters.storage.replicated_spaces.membership.snapshot import RemoteCandidate
from mobe.core.runtime.ports import SpaceAdmissionSnapshot, SpaceProtectedDocument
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


def test_local_read_remains_available_but_stale_snapshot_stops_writes(replica):
    fs = replica()
    space_id = fs.create_space("notes").space_id
    fs.write_text(space_id, "note", "base")
    first = _policy(fs, space_id, 1, ((OWNER, "rw"),))
    fs.install_admission_snapshot(space_id, first, expected_version=None)
    fs.invite(space_id, MEMBER)
    assert fs.read_text(space_id, "note")[0] == "base"
    with pytest.raises(OrgFsError, match="unavailable"):
        fs.write_text(space_id, "note", "blocked")
    second = _policy(fs, space_id, 2, ((OWNER, "rw"), (MEMBER, "ro")))
    fs.install_admission_snapshot(space_id, second, expected_version=1)
    fs.close_effects()

    member = replica(MEMBER)
    member.load_space(space_id)
    assert member.read_text(space_id, "note")[0] == "base"
    with pytest.raises(OrgFsError, match="not-a-member"):
        member.write_text(space_id, "note", "blocked")
    with pytest.raises(OrgFsError, match="not-owner"):
        member.install_admission_snapshot(space_id, replace(second, version=3), expected_version=2)
    member.close_effects()
    reopened = replica()
    reopened.load_space(space_id)
    reopened.write_text(space_id, "note", "allowed")
    assert reopened.read_text(space_id, "note")[0] == "allowed"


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


def test_staged_remote_rechecks_exact_candidate_against_installed_policy(replica):
    proofs = {}
    fs = replica(remote_writer_verifier=proofs.get)
    space_id = fs.create_space("notes").space_id
    fs.invite(space_id, MEMBER)
    doc = fs.write_text(space_id, "note", "base").doc_id
    origin = LocalOrgFs(author=MEMBER)
    try:
        origin.begin_join(space_id)
        source, target = fs.sync_host(space_id), origin.sync_host(space_id)
        for doc_id in ("meta", "tree", doc):
            update, vector = source.read_update(doc_id, b"\x00")
            assert isinstance(target.apply_remote(doc_id, update, vector, "original"), Accepted)
        origin.complete_join(space_id)
        origin.write_text(space_id, "note", "remote change")
        update, vector = target.read_update(doc, source.read_vectors((doc,))[doc])
        first = _policy(fs, space_id, 1, ((OWNER, "rw"), (MEMBER, "ro")))
        fs.install_admission_snapshot(space_id, first, expected_version=None)

        def apply():
            return source.apply_remote(doc, update, vector, "relay")

        assert apply() == Pending("authority")
        assert fs.read_text(space_id, "note")[0] == "base"

        key = RemoteCandidate(space_id, doc, update, vector, "relay", 1, first.digest)
        proofs[replace(key, doc_id="tree")] = MEMBER
        proofs[replace(key, update=b"\x00\x00")] = MEMBER
        proofs[replace(key, expected_vector=b"\x00")] = MEMBER
        proofs[replace(key, policy_digest="other")] = MEMBER
        assert apply() == Pending("authority")
        proofs[key] = MEMBER
        assert apply() == Rejected("not-a-member", {"docId": doc, "reason": "installed-admission"})
        assert fs.read_text(space_id, "note")[0] == "base"
        second = _policy(fs, space_id, 2, ((MEMBER, "rw"),))
        fs.install_admission_snapshot(space_id, second, expected_version=1)
        assert apply() == Pending("authority")
        proofs[replace(key, policy_version=2, policy_digest=second.digest)] = MEMBER
        fs.close_effects()

        without_verifier = replica()
        without_verifier.load_space(space_id)
        source = without_verifier.sync_host(space_id)
        assert apply() == Pending("authority")
        assert without_verifier.read_text(space_id, "note")[0] == "base"
        without_verifier.close_effects()

        fs = replica(remote_writer_verifier=proofs.get)
        fs.load_space(space_id)
        source = fs.sync_host(space_id)
        tree_before = source.read_vectors(("tree",))["tree"]
        assert apply() == Accepted()
        assert fs.read_text(space_id, "note")[0] == "remote change"
        fs.repair_frontiers(space_id, (doc,))
        assert source.read_vectors(("tree",))["tree"] == tree_before
    finally:
        origin.close_effects()


def test_remote_control_updates_can_catch_up_a_stale_snapshot(replica):
    proofs = {}
    fs = replica(remote_writer_verifier=proofs.get)
    space_id = fs.create_space("notes").space_id
    first = _policy(fs, space_id, 1, ((OWNER, "rw"),))
    fs.install_admission_snapshot(space_id, first, expected_version=None)
    fs.invite(space_id, MEMBER)
    source = fs.sync_host(space_id)
    origin = LocalOrgFs(author=OWNER)
    try:
        origin.begin_join(space_id)
        target = origin.sync_host(space_id)
        for doc_id in ("meta", "tree"):
            update, vector = source.read_update(doc_id, b"\x00")
            assert target.apply_remote(doc_id, update, vector, "relay") == Accepted()
        origin.complete_join(space_id)
        origin.remove_member(space_id, MEMBER)
        update, vector = target.read_update("meta", source.read_vectors(("meta",))["meta"])
        key = RemoteCandidate(space_id, "meta", update, vector, "relay", 1, first.digest)
        assert source.apply_remote("meta", update, vector, "relay") == Pending("authority")
        proofs[key] = MEMBER
        assert source.apply_remote("meta", update, vector, "relay").code == "not-owner"
        proofs[key] = OWNER
        assert source.apply_remote("meta", update, vector, "relay") == Accepted()
        assert next(row for row in fs.read_space_members(space_id).rows if row.principal == MEMBER).removed_at
        with pytest.raises(OrgFsError, match="unavailable"):
            fs.write_text(space_id, "note", "blocked until policy is updated")
    finally:
        origin.close_effects()


def test_controller_can_install_a_rule_bound_to_a_committed_protected_document(replica):
    owner = replica()
    space_id = owner.create_space("group-acme").space_id
    owner.invite(space_id, MEMBER)
    owner.mkdir(space_id, "directory")
    owner.mkdir(space_id, "directory/devices")
    owner.mkdir(space_id, "directory/devices/space-owner")
    path = "directory/devices/space-owner/laptop.json"
    node = owner.write_text(space_id, path, "{}")
    rule = SpaceProtectedDocument(path, node.node_id, node.doc_id, ())
    first = replace(_policy(owner, space_id, 1, ((OWNER, "rw"), (MEMBER, "rw"))), documents=(rule,))
    for bad in (
        replace(rule, node_id="some-other-node"),
        replace(rule, authors=(MEMBER,)),
    ):
        with pytest.raises(OrgFsError, match="protected-path"):
            owner.install_admission_snapshot(space_id, replace(first, documents=(bad,)), expected_version=None)
    assert owner.read_admission_snapshot(space_id) is None
    owner.install_admission_snapshot(space_id, first, expected_version=None)
    with pytest.raises(OrgFsError, match="protected-path"):
        owner.write_text(space_id, path, "refused")
    assert owner.read_text(space_id, path)[0] == "{}"
    owner.close_effects()

    member = replica(MEMBER)
    member.load_space(space_id)
    assert member.read_admission_snapshot(space_id) == first
    assert member.read_admission_snapshot(space_id).digest == first.digest
    with pytest.raises(OrgFsError, match="not-owner"):
        member.install_admission_snapshot(space_id, replace(first, version=2, documents=()), expected_version=1)
    member.close_effects()

    owner = replica()
    owner.load_space(space_id)
    second = replace(first, version=2, documents=(replace(rule, authors=(OWNER,)),))
    owner.install_admission_snapshot(space_id, second, expected_version=1)
    owner.write_text(space_id, path, '{"deviceId":"laptop"}')
    assert owner.read_text(space_id, path)[0] == '{"deviceId":"laptop"}'


def test_protected_content_checks_independent_writer_even_with_no_new_author(replica):
    proofs = {}
    fs = replica(remote_writer_verifier=proofs.get)
    space_id = fs.create_space("group-acme").space_id
    fs.invite(space_id, MEMBER)
    fs.mkdir(space_id, "directory")
    fs.mkdir(space_id, "directory/devices")
    path = "directory/devices/space-owner/laptop.json"
    fs.mkdir(space_id, "directory/devices/space-owner")
    node = fs.write_text(space_id, path, "{}")
    doc = node.doc_id
    first = _policy(fs, space_id, 1, ((OWNER, "rw"), (MEMBER, "rw")))
    fs.install_admission_snapshot(space_id, first, expected_version=None)
    source = fs.sync_host(space_id)
    origin = LocalOrgFs(author=OWNER)
    try:
        origin.begin_join(space_id)
        target = origin.sync_host(space_id)
        for doc_id in ("meta", "tree", doc):
            update, vector = source.read_update(doc_id, b"\x00")
            assert target.apply_remote(doc_id, update, vector, "relay") == Accepted()
        origin.complete_join(space_id)
        origin.write_text(space_id, path, '{"deviceId":"laptop"}')
        update, vector = target.read_update(doc, source.read_vectors((doc,))[doc])
        key = RemoteCandidate(space_id, doc, update, vector, "relay", 1, first.digest)
        assert source.apply_remote(doc, update, vector, "relay") == Pending("authority")
        proofs[key] = MEMBER
        assert source.apply_remote(doc, update, vector, "relay").code == "protected-path"
        assert fs.read_text(space_id, path)[0] == "{}"
        second = replace(first, version=2, documents=(SpaceProtectedDocument(path, node.node_id, doc, ()),))
        fs.install_admission_snapshot(space_id, second, expected_version=1)
        proofs[replace(key, policy_version=2, policy_digest=second.digest)] = OWNER
        assert source.apply_remote(doc, update, vector, "relay").code == "protected-path"
        assert fs.read_text(space_id, path)[0] == "{}"
        third = replace(first, version=3)
        fs.install_admission_snapshot(space_id, third, expected_version=2)
        proofs[replace(key, policy_version=3, policy_digest=third.digest)] = OWNER
        assert source.apply_remote(doc, update, vector, "relay") == Accepted()
        assert fs.read_text(space_id, path)[0] == '{"deviceId":"laptop"}'
    finally:
        origin.close_effects()
