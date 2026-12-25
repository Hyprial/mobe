"""Purge a catalog left by joining another user's space."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import errno
from itertools import product
from pathlib import Path
import shutil
from uuid import uuid4

from pycrdt import Map
import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.membership.authorship import row_author
from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import encode_record
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.kernel import link_directory
from tests.daemon.orgfs.contracts.support.network import FakeSession
from tests.daemon.orgfs.runtime_state.support import Peers, eventually, snapshot


@pytest.fixture
def joined(tmp_path, monkeypatch):
    peers = Peers(tmp_path / "peers")
    try:
        owner = peers.add("node-a", "user:a")
        member = peers.add("node-b", "user:b")
        sid, interrupted = _capture_join(owner, member, tmp_path, monkeypatch, "team")
        yield peers, owner, member, sid, interrupted
    finally:
        peers.close()


def _capture_join(owner, member, tmp_path, monkeypatch, name, **create_options):
    sid = owner.fs.create_space(name, **create_options).space_id
    owner.fs.mkdir(sid, "from-owner")
    owner.fs.write_text(sid, "from-owner/message.md", "full owner content")
    owner.fs.invite(sid, member.author, "rw")
    assert owner.fs.flush_broadcasts(sid)
    interrupted = tmp_path / "interrupted" / sid
    drop = OrgFsRuntime._drop_join_marker

    def capture(runtime, space_id):
        if runtime is member.runtime and space_id == sid and not interrupted.exists():
            shutil.copytree(member.spaces_root / sid, interrupted)
        return drop(runtime, space_id)

    with monkeypatch.context() as fault:
        fault.setattr(OrgFsRuntime, "_drop_join_marker", capture)
        assert member.fs.join(sid).owner == owner.author
    assert (interrupted / "join.pending").is_file()
    assert list((interrupted / "docs").iterdir()) == []
    return sid, interrupted


def _leftover(member, sid, interrupted, *, keep_json=False, keep_meta=True, keep_docs=True):
    member.close()
    path = member.spaces_root / sid
    shutil.rmtree(path)
    shutil.copytree(interrupted, path)
    (path / "join.pending").unlink()
    if not keep_json:
        (path / "space.json").unlink()
    if not keep_meta:
        (path / "meta.delta").unlink()
    if not keep_docs:
        (path / "docs").rmdir()
    return path


REFUSAL_MESSAGES = {
    "local-tree-author": "This device holds changes you made in this space, so it cannot be purged.",
    "unknown-tree-author": "This device cannot tell who made some of the changes in this space, so it cannot be purged.",
    "unreadable-purge-tree": "The file list of this space cannot be read on this device, so it cannot be purged.",
    "unreadable-purge-metadata": "The details of this space cannot be read on this device, so it cannot be purged.",
    "local-content": "This device holds content for this space, so it cannot be purged.",
    "pending-write": "This device has unfinished changes in this space, so it cannot be purged.",
    "conflicting-purge-metadata": "The owner of this space cannot be confirmed on this device, so it cannot be purged.",
    "unreadable-purge-content": "This device cannot check whether it holds content for this space, so it cannot be purged.",
    "unreadable-acl-binding": "This device cannot check whether an organization still uses this space, so it cannot be purged.",
    "refusal-no-longer-matches": (
        "This space changed after the daemon started, so it cannot be purged. Restart the daemon and check it again."
    ),
}


def _assert_refused(runtime, sid, path, reason):
    before = snapshot(path)
    with pytest.raises(OrgFsError) as refused:
        runtime.purge_space(sid)
    assert refused.value.details["reason"] == reason
    if reason in REFUSAL_MESSAGES:
        expected = REFUSAL_MESSAGES[reason]
        if reason != "unreadable-acl-binding" and not (path / "space.json").exists():
            expected += " The file space.json is missing. Put it back and restart the daemon."
        assert refused.value.message == expected
    assert snapshot(path) == before
    assert not runtime._intent_path(sid).exists()


def _rewrite(path, doc, mutate):
    vector = doc.get_state()
    mutate(doc)
    with path.open("ab") as stream:
        stream.write(encode_record(doc.get_update(vector)))


@pytest.mark.parametrize(("keep_json", "keep_meta", "keep_docs"), [
    (layout, meta, docs) for layout, meta, docs in product((False, True), repeat=3)
    if not (layout and meta)
])
def test_foreign_interrupted_join_purge_is_local_and_allows_rejoin(joined, keep_json, keep_meta, keep_docs):
    _, owner, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted, keep_json=keep_json, keep_meta=keep_meta, keep_docs=keep_docs)
    runtime = member.open()
    with pytest.raises(OrgFsError) as refusal:
        member.fs.space_meta(sid)
    assert refusal.value.details["reason"] == ("owner-metadata-missing" if keep_json else "unknown-space-json")
    content = "from-owner/message.md"

    def owner_state():
        return owner.fs.space_meta(sid), owner.fs.members(sid), owner.fs.read_text(sid, content), snapshot(owner.spaces_root / sid)

    before = owner_state()
    assert runtime.purge_space(sid) == {"spaceId": sid, "purged": True, "localOnly": True}
    assert not path.exists() and not runtime._intent_path(sid).exists()
    assert owner_state() == before
    assert member.fs.join(sid).space_id == sid

    def check_content():
        member.sync(sid).sync_from(owner.node_id)
        assert member.fs.read_text(sid, content)[0] == "full owner content"

    eventually(check_content)
    for _ in range(3):
        owner.sync(sid).sync_from(member.node_id)
        member.sync(sid).sync_from(owner.node_id)
        assert owner_state() == before


@pytest.mark.parametrize(("case", "reason"), [
    ("document", "local-content"),
    ("pending", "pending-write"),
    ("pending-temp", "pending-write"),
    ("local-tombstone", "local-tree-author"),
    ("missing-author", "unknown-tree-author"),
    ("malformed-author", "unknown-tree-author"),
    ("malformed-row", "unreadable-purge-tree"),
    ("torn-tree", "unreadable-purge-tree"),
    ("torn-meta", "unreadable-purge-metadata"),
    ("local-meta", "conflicting-purge-metadata"),
    ("docs-link", "local-content"),
])
def test_foreign_leftover_with_preserved_or_uncertain_data_refuses(joined, case, reason):
    _, _, member, sid, interrupted = joined
    meta, tree = member.runtime._preview_catalog(member.spaces_root / sid)
    path = _leftover(member, sid, interrupted)
    runtime = member.open()
    if case == "document":
        (path / "docs" / "local.delta").write_bytes(b"retained content")
    elif case.startswith("pending"):
        name = "batch.pending.tmp" if case.endswith("temp") else "batch.pending"
        (path / name).write_bytes(b"uncommitted data")
    elif case == "docs-link":
        (path / "docs").rmdir()
        target = path.parent.parent / "outside-docs"
        target.mkdir()
        link_directory(target, path / "docs")
    elif case.startswith("torn-"):
        with (path / (case.removeprefix("torn-") + ".delta")).open("ab") as stream:
            stream.write(b"partial")
    elif case == "local-meta":
        _rewrite(path / "meta.delta", meta, lambda doc: doc.get("space", type=Map).__setitem__("owner", member.author))
    else:
        key = next(key for key in tree.nodes.keys() if key != "root")
        raw = tree.nodes[key]
        assert '"author":"user:a"' in raw
        replacements = {
            "local-tombstone": raw.replace('"author":"user:a"', '"author":"user:b"').replace('"deleted":false', '"deleted":true'),
            "missing-author": raw.replace('"author":"user:a",', ""),
            "malformed-author": raw.replace('"author":"user:a"', '"author":"user:a:device"'),
            "malformed-row": "{",
        }
        _rewrite(path / "tree.delta", tree.doc, lambda doc: tree.nodes.__setitem__(key, replacements[case]))
    _assert_refused(runtime, sid, path, reason)


@pytest.mark.parametrize("case", ["unknown-file", "unknown-directory", "future-layout", "legacy-replica"])
def test_unchecked_storage_is_preserved(joined, case):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted)
    runtime = member.open()
    if case == "unknown-file":
        extra = path / "notes.txt"
    elif case == "unknown-directory":
        extra = path / "other" / "changes"
    elif case == "future-layout":
        extra = path / "space.json"
    else:
        extra = runtime.state_dir / "orgfs" / "replica" / sid / "journal.sqlite3"
    payload = b'{"layoutVersion":4}' if case == "future-layout" else b"unchecked data"
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_bytes(payload)
    _assert_refused(runtime, sid, path, "unreadable-purge-content")
    assert extra.read_bytes() == payload
    extra.unlink()
    if case == "unknown-directory":
        extra.parent.rmdir()
    assert runtime.purge_space(sid)["purged"]
    assert not path.exists()
    if case == "legacy-replica":
        assert not extra.parent.exists()


def test_legacy_replica_populated_after_detach_is_preserved(joined, monkeypatch):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted)
    runtime = member.open()
    replica = runtime.state_dir / "orgfs" / "replica" / sid
    replica.mkdir(parents=True)
    journal = replica / "journal.sqlite3"
    detach = runtime._detach_space

    def arrive(space_id):
        detach(space_id)
        journal.write_bytes(b"arrived during detach")

    with monkeypatch.context() as fault:
        fault.setattr(runtime, "_detach_space", arrive)
        _assert_refused(runtime, sid, path, "unreadable-purge-content")
    assert journal.read_bytes() == b"arrived during detach"
    journal.unlink()
    assert runtime.purge_space(sid)["purged"]
    assert not replica.exists()


def test_interrupted_writer_temporaries_remain_purgeable(joined):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted)
    for name in ("space.json.tmp", "meta.state.tmp", "tree.state.tmp", "admission.json.tmp", ".join.pending.ab12_cd3.tmp"):
        (path / name).write_bytes(b"interrupted temporary write")
    assert member.open().purge_space(sid)["purged"]
    assert not path.exists()


@pytest.mark.parametrize("metadata", ["missing", "ownerless", "different-foreign-owner"])
def test_several_foreign_authors_are_eligible(joined, metadata):
    _, _, member, sid, interrupted = joined
    meta, tree = member.runtime._preview_catalog(member.spaces_root / sid)
    path = _leftover(member, sid, interrupted, keep_meta=metadata != "missing")
    key = next(key for key in tree.nodes.keys() if key != "root")
    changed = tree.nodes[key].replace('"author":"user:a"', '"author":"user:c"')
    _rewrite(path / "tree.delta", tree.doc, lambda doc: tree.nodes.__setitem__(key, changed))
    if metadata == "ownerless":
        _rewrite(path / "meta.delta", meta, lambda doc: doc.get("space", type=Map).__delitem__("owner"))
    if metadata == "different-foreign-owner":
        def update_metadata(doc):
            info = doc.get("space", type=Map)
            info["owner"] = "user:d"
            info["modifiedBy"] = member.author
        _rewrite(path / "meta.delta", meta, update_metadata)
    assert member.open().purge_space(sid)["purged"]
    assert not path.exists()


def test_foreign_leftover_refuses_without_identifiable_local_user(joined, monkeypatch):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted)
    runtime = member.open()
    monkeypatch.setattr(runtime, "author", None)
    _assert_refused(runtime, sid, path, "unknown-tree-author")


def test_foreign_leftover_refuses_when_local_content_cannot_be_checked(joined, monkeypatch):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted)
    runtime = member.open()

    def fail(space_id):
        assert space_id == sid
        raise OSError(errno.EIO, "I/O error checking binary content")

    monkeypatch.setattr(runtime.blobs, "references", fail)
    _assert_refused(runtime, sid, path, "unreadable-purge-content")


@pytest.mark.parametrize("owner", ["foreign", "local", "local-with-other-members", "missing"])
def test_empty_tree_falls_back_to_owner_and_member_checks(joined, owner):
    _, _, member, sid, interrupted = joined
    meta, tree = member.runtime._preview_catalog(member.spaces_root / sid)
    path = _leftover(member, sid, interrupted, keep_meta=owner != "missing")
    runtime = member.open()
    _rewrite(path / "tree.delta", tree.doc, lambda doc: tree.nodes.clear())
    if owner.startswith("local"):
        def own(doc):
            doc.get("space", type=Map)["owner"] = member.author
            if owner == "local":
                doc.get("members", type=Map).clear()
        _rewrite(path / "meta.delta", meta, own)
        if owner == "local":
            assert runtime.purge_space(sid)["purged"]
            assert not path.exists()
        else:
            _assert_refused(runtime, sid, path, "other-members")
    else:
        _assert_refused(runtime, sid, path, "not-local-owner")


@pytest.mark.parametrize("keep_json", [False, True])
def test_readable_ownerless_metadata_uses_the_foreign_tree_author(joined, keep_json):
    _, _, member, sid, interrupted = joined
    meta, _ = member.runtime._preview_catalog(member.spaces_root / sid)
    path = _leftover(member, sid, interrupted, keep_json=keep_json)
    _rewrite(path / "meta.delta", meta, lambda doc: doc.get("space", type=Map).__delitem__("owner"))
    runtime = member.open()
    assert runtime.facade.has_refused_space(sid)
    assert runtime.purge_space(sid)["purged"]
    assert not path.exists()


@pytest.mark.parametrize("method", ["lstat", "read_bytes"])
@pytest.mark.parametrize("error", [PermissionError(errno.EACCES, "denied"), OSError(errno.EIO, "I/O error")])
def test_metadata_lookup_failure_is_never_absence(joined, monkeypatch, error, method):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted, keep_meta=False)
    runtime = member.open()
    read = getattr(Path, method)

    def fail(candidate, *args, **kwargs):
        if candidate == path / "meta.delta":
            raise error
        return read(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, method, fail)
    _assert_refused(runtime, sid, path, "unreadable-purge-metadata")


@pytest.mark.parametrize("change_at", ["detach", "restart"])
def test_purge_rechecks_fenced_contents_after_detach_and_on_replay(joined, monkeypatch, change_at):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted, keep_meta=False)
    runtime = member.open()
    content = path / "docs" / "arrived"
    initial = snapshot(path)
    if change_at == "detach":
        detach = runtime._detach_space

        def change(space_id):
            detach(space_id)
            content.write_bytes(b"arrived during detach")

        with monkeypatch.context() as fault:
            fault.setattr(runtime, "_detach_space", change)
            with pytest.raises(OrgFsError) as refused:
                runtime.purge_space(sid)
        assert refused.value.details["reason"] == "local-content"
        assert snapshot(path) == {**initial, "docs/arrived": b"arrived during detach"}
    else:
        def interrupt(*args):
            raise OSError("interrupted before storage deletion")

        with monkeypatch.context() as fault:
            fault.setattr(runtime, "_retire_space_directory", interrupt)
            with pytest.raises(OrgFsError, match="space-purge-incomplete"):
                runtime.purge_space(sid)
        assert runtime._read_space_purge_intent(sid).state == "detached"
        member.close()
        content.write_bytes(b"arrived while stopped")
        member.open()
        assert snapshot(path) == {**initial, "docs/arrived": b"arrived while stopped"}
        runtime = member.runtime
    assert not runtime._intent_path(sid).exists()
    assert sid not in runtime._purging_spaces
    guard = runtime._refused_purge_guard_path(sid)
    assert guard.is_dir()
    _assert_refused(runtime, sid, path, "local-content")
    content.unlink()
    assert runtime.purge_space(sid)["purged"]
    assert not guard.exists()


def test_purge_rechecks_if_the_catalog_was_repaired_after_detach(joined, monkeypatch):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted, keep_json=True, keep_meta=False)
    runtime = member.open()
    detach = runtime._detach_space

    def repair(space_id):
        detach(space_id)
        shutil.copyfile(interrupted / "meta.delta", path / "meta.delta")

    monkeypatch.setattr(runtime, "_detach_space", repair)
    with pytest.raises(OrgFsError) as refused:
        runtime.purge_space(sid)
    assert refused.value.details["reason"] == "refusal-no-longer-matches"
    assert refused.value.message == REFUSAL_MESSAGES["refusal-no-longer-matches"]
    expected = snapshot(interrupted)
    del expected["join.pending"]
    assert snapshot(path) == expected


def test_same_user_on_another_device_is_local(joined):
    peers, owner, member, sid, interrupted = joined
    peer = peers.add("another-node", owner.author)
    _, tree = member.runtime._preview_catalog(member.spaces_root / sid)
    path = _leftover(member, sid, interrupted, keep_meta=False)
    key = next(key for key in tree.nodes.keys() if key != "root")
    changed = tree.nodes[key].replace('"author":"user:a"', '"author":"user:c"')
    _rewrite(path / "tree.delta", tree.doc, lambda doc: tree.nodes.__setitem__(key, changed))
    target = peer.spaces_root / sid
    peer.close()
    shutil.copytree(path, target)
    _assert_refused(peer.open(), sid, target, "local-tree-author")


@pytest.mark.parametrize("binding", ["joined", "shared", "unreadable", "lookup-error", "absent"])
def test_foreign_leftover_checks_all_possible_organization_bindings(joined, monkeypatch, binding):
    _, _, member, sid, interrupted = joined
    directory = str(uuid4())
    member.fs.create_space(f"group-{directory}", space_id=directory)
    member.fs.update_space_meta(directory, {"aclSpaceId": sid})
    if binding == "shared":
        deleted = str(uuid4())
        member.fs.create_space(f"group-{deleted}", space_id=deleted)
        member.fs.update_space_meta(deleted, {"aclSpaceId": sid})
        member.runtime._record_deleted_org(f"group-{deleted}")
    path = _leftover(member, sid, interrupted, keep_meta=False)
    directory_path = member.spaces_root / directory
    if binding == "absent":
        shutil.rmtree(directory_path)
    elif binding in {"unreadable", "lookup-error"}:
        (directory_path / "space.json").unlink()
        if binding == "unreadable":
            (directory_path / "meta.delta").write_bytes(b"damaged catalog")
    runtime = member.open()
    if binding == "lookup-error":
        read = Path.read_bytes

        def fail(candidate):
            if candidate == directory_path / "meta.delta":
                raise OSError(errno.EIO, "I/O error reading organization binding")
            return read(candidate)

        monkeypatch.setattr(Path, "read_bytes", fail)
    if binding == "absent":
        assert runtime.purge_space(sid)["purged"]
    else:
        reason = "org-not-deleted" if binding in {"joined", "shared"} else "unreadable-acl-binding"
        _assert_refused(runtime, sid, path, reason)


@pytest.mark.parametrize("organization", [False, True])
def test_in_progress_and_completed_foreign_joins_refuse_purge(tmp_path, monkeypatch, organization):
    peers = Peers(tmp_path / "peers")
    try:
        owner = peers.add("node-a", "user:a")
        member = peers.add("node-b", "user:b")
        sid = str(uuid4())
        name = f"group-{sid}" if organization else "team"
        _, interrupted = _capture_join(owner, member, tmp_path, monkeypatch, name, space_id=sid)
        eventually(lambda: member.fs.read_text(sid, "from-owner/message.md"))
        peers.disconnect(member)
        path = member.spaces_root / sid
        _assert_refused(member.runtime, sid, path, "not-local-owner")
        path = _leftover(member, sid, interrupted)
        runtime = member.open()
        if organization:
            _assert_refused(runtime, sid, path, "org-not-deleted")
        shutil.copyfile(interrupted / "join.pending", path / "join.pending")
        _assert_refused(runtime, sid, path, "join-incomplete")
        (path / "join.pending").unlink()
        if organization:
            _assert_refused(runtime, sid, path, "org-not-deleted")
        else:
            assert runtime.purge_space(sid)["purged"]
    finally:
        peers.close()


def test_preexisting_retired_directory_is_not_overwritten(joined):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted)
    runtime = member.open()
    retired = path.with_name(f".discard-{sid}")
    retired.mkdir()
    retained = retired / "earlier"
    retained.write_bytes(b"earlier retirement")
    before = snapshot(path)
    _assert_refused(runtime, sid, path, "space-discard-incomplete")
    assert retained.read_bytes() == b"earlier retirement"
    runtime = member.reopen()
    assert not retired.exists()
    assert snapshot(path) == before
    assert runtime.purge_space(sid)["purged"]


@pytest.fixture
def adjacent_leftovers(joined, tmp_path, monkeypatch, request):
    _, owner, member, sid, interrupted = joined
    count = getattr(request, "param", 2)
    catalogs = [(sid, interrupted)]
    for index in range(1, count):
        catalogs.append(_capture_join(owner, member, tmp_path, monkeypatch, f"team {index}"))
    paths = {
        sid: _leftover(member, sid, interrupted, keep_json=index % 2 == 0, keep_meta=False)
        for index, (sid, interrupted) in enumerate(catalogs)
    }
    return owner, member, paths


@pytest.mark.parametrize("adjacent_leftovers", [2, 3], indirect=True)
def test_metadata_less_leftovers_can_be_purged_and_rejoined(adjacent_leftovers):
    owner, member, paths = adjacent_leftovers
    runtime = member.open()
    remaining = {sid: snapshot(path) for sid, path in paths.items()}
    for sid, path in paths.items():
        assert runtime.purge_space(sid)["purged"]
        assert not path.exists()
        del remaining[sid]
        for other, before in remaining.items():
            assert snapshot(paths[other]) == before
            assert not runtime._intent_path(other).exists()
        assert member.fs.join(sid).space_id == sid

        def check_content():
            member.sync(sid).sync_from(owner.node_id)
            assert member.fs.read_text(sid, "from-owner/message.md")[0] == "full owner content"

        eventually(check_content)


class PurgeInterrupted(BaseException):
    pass


@pytest.mark.parametrize("interruption", ["partly-removed", "replaced-during-removal", "replaced-after-removal"])
def test_restart_finishes_a_partly_removed_leftover(adjacent_leftovers, monkeypatch, tmp_path, interruption):
    owner, member, paths = adjacent_leftovers
    (sid, path), (other, other_path) = paths.items()
    before = snapshot(other_path)
    runtime = member.open()
    retired = path.with_name(f".discard-{sid}")
    remove_tree = shutil.rmtree

    def interrupt(candidate, *args, **kwargs):
        candidate = Path(candidate)
        if candidate == retired and (candidate / "tree.delta").is_file():
            if interruption == "replaced-after-removal":
                remove_tree(candidate, *args, **kwargs)
            else:
                (candidate / "tree.delta").unlink()
            raise PurgeInterrupted
        return remove_tree(candidate, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(shutil, "rmtree", interrupt)
        with pytest.raises(PurgeInterrupted):
            runtime.purge_space(sid)
    assert runtime._read_space_purge_intent(sid).state == "retired"
    assert retired.is_dir() == (interruption != "replaced-after-removal")
    assert not path.exists()
    member.close()
    if interruption != "partly-removed":
        peers = Peers(tmp_path / "replacement")
        try:
            replacement = peers.add("node-replacement", member.author)
            replacement.fs.create_space("replacement", space_id=sid)
            replacement.fs.write_text(sid, "new.md", "new content")
            replacement.close()
            shutil.copytree(replacement.spaces_root / sid, path)
        finally:
            peers.close()
        replacement_bytes = snapshot(path)
    with monkeypatch.context() as fault:
        if interruption == "replaced-after-removal":
            identify = OrgFsRuntime._purge_target

            def identify_retired_only(runtime, candidate):
                assert candidate != path, "replay reconsidered the UUID after retirement was durable"
                return identify(runtime, candidate)

            fault.setattr(OrgFsRuntime, "_purge_target", identify_retired_only)
        runtime = member.open()
    assert not runtime._intent_path(sid).exists()
    assert not retired.exists()
    assert snapshot(other_path) == before
    assert not runtime._intent_path(other).exists()
    if interruption != "partly-removed":
        assert snapshot(path) == replacement_bytes
        assert member.fs.read_text(sid, "new.md")[0] == "new content"
        return
    assert not path.exists()
    assert member.fs.join(sid).space_id == sid

    def check_content():
        member.sync(sid).sync_from(owner.node_id)
        assert member.fs.read_text(sid, "from-owner/message.md")[0] == "full owner content"

    eventually(check_content)


@pytest.mark.parametrize("restart", [False, True])
def test_read_only_checkout_removal_recovers(joined, monkeypatch, restart):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted)
    checkout = path / "checkout"
    directory = checkout / "d"
    directory.mkdir(parents=True)
    projected = directory / "projected.md"
    projected.write_bytes(b"generated projection")
    projected.chmod(0o444)
    directory.chmod(0o555)
    checkout.chmod(0o555)
    runtime = member.open()
    retired = path.with_name(f".discard-{sid}")
    remove_tree = shutil.rmtree

    def fail_once(candidate, *args, **kwargs):
        if Path(candidate) == retired:
            (retired / "tree.delta").unlink()
            (retired / "checkout" / "d").chmod(0o555)
            (retired / "checkout").chmod(0o555)
            raise PermissionError(errno.EACCES, "checkout removal interrupted")
        return remove_tree(candidate, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(shutil, "rmtree", fail_once)
        with pytest.raises(OrgFsError) as error:
            runtime.purge_space(sid)
    assert error.value.details["reason"] == "deletion-race"
    assert not path.exists() and retired.exists()
    if restart:
        member.close()
        runtime = member.open()
    else:
        assert runtime.purge_space(sid)["purged"]
    assert not path.exists() and not retired.exists()
    assert not runtime._intent_path(sid).exists()


@pytest.mark.parametrize("already_swept", [False, True])
def test_interrupted_retirement_reclaims_recorded_candidates(joined, monkeypatch, already_swept):
    _, _, member, sid, interrupted = joined
    path = _leftover(member, sid, interrupted)
    runtime = member.open()
    digest = runtime.blobs.put(sid, b"unreferenced bytes", reason="cache")
    runtime.blobs.unpin(sid, digest, "cache")
    save = runtime._save_space_purge_intent
    retired = path.with_name(f".discard-{sid}")
    remove_tree = shutil.rmtree

    def save_with_candidate(space_id, intent):
        if intent.retirement is not None:
            intent = replace(intent, cleanup_digests=(digest,))
        save(space_id, intent)

    def interrupt(candidate, *args, **kwargs):
        if Path(candidate) == retired:
            raise PurgeInterrupted
        return remove_tree(candidate, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(runtime, "_save_space_purge_intent", save_with_candidate)
        fault.setattr(shutil, "rmtree", interrupt)
        with pytest.raises(PurgeInterrupted):
            runtime.purge_space(sid)
    assert runtime.blobs.contains(digest)
    assert runtime._read_space_purge_intent(sid).cleanup_digests == (digest,)
    member.close()
    if already_swept:
        shutil.rmtree(retired)
    runtime = member.open()
    assert not retired.exists() and not runtime._intent_path(sid).exists()

    def reclaimed():
        runtime._retry_blob_reclaims()
        assert not runtime.blobs.contains(digest)

    eventually(reclaimed)


def test_refused_purge_holds_both_space_locks_through_retirement(adjacent_leftovers, monkeypatch):
    _, member, paths = adjacent_leftovers
    sid, other = paths
    runtime = member.open()
    retire = runtime._retire_space_directory

    def check_locks():
        for candidate in (sid, other):
            lock = runtime.facade._space_lock(candidate)
            if lock.acquire(blocking=False):
                lock.release()
                pytest.fail(f"purge released the space lock for {candidate} before retirement")

    def check_then_retire(*args):
        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(check_locks).result(timeout=5)
        return retire(*args)

    monkeypatch.setattr(runtime, "_retire_space_directory", check_then_retire)
    assert runtime.purge_space(sid)["purged"]


@pytest.mark.parametrize("fault", ["binary", "damaged-meta", "lookup-error", "read-error", "lookup-binding", "joined-binding"])
def test_only_fully_eligible_leftovers_can_be_ignored(adjacent_leftovers, monkeypatch, fault):
    _, member, paths = adjacent_leftovers
    (sid, path), (other, other_path) = paths.items()
    runtime = member.open()
    events = []
    monkeypatch.setattr(runtime, "_log", lambda level, event, **fields: events.append((event, fields)))
    if fault == "binary":
        payload = b"retained by the other space"
        digest = runtime.blobs.put(other, payload, reason="own-write")
    elif fault in {"damaged-meta", "read-error"}:
        (other_path / "meta.delta").write_bytes(b"retained metadata")
    elif fault == "lookup-binding":
        monkeypatch.setattr(runtime, "_space_binding_state", lambda item: (
            {"org": f"group-{other}", "state": "joined"} if item == other else None
        ))
    elif fault == "joined-binding":
        directory = str(uuid4())
        member.fs.create_space(f"group-{directory}", space_id=directory)
        member.fs.update_space_meta(directory, {"aclSpaceId": other})
    before = snapshot(other_path)
    with monkeypatch.context() as io_fault:
        if fault in {"lookup-error", "read-error"}:
            method = "lstat" if fault == "lookup-error" else "read_bytes"
            call = getattr(Path, method)

            def fail(candidate):
                if candidate == other_path / "meta.delta":
                    raise OSError(errno.EIO, "I/O error checking metadata")
                return call(candidate)

            io_fault.setattr(Path, method, fail)
        _assert_refused(runtime, sid, path, "unreadable-acl-binding")
    assert ("orgfs.space-purge.refused", {"spaceId": sid, "reason": "unreadable-acl-binding"}) in events
    assert snapshot(other_path) == before
    assert not runtime._intent_path(other).exists()
    if fault == "binary":
        assert runtime.blobs.get(other, digest) == payload


@pytest.mark.parametrize("change_at", ["detach", "restart"])
def test_purge_rechecks_other_metadata_less_leftovers(adjacent_leftovers, monkeypatch, change_at):
    _, member, paths = adjacent_leftovers
    (sid, path), (other, other_path) = paths.items()
    runtime = member.open()
    before = snapshot(path)
    other_before = snapshot(other_path)
    content = other_path / "docs" / "arrived"
    if change_at == "detach":
        detach = runtime._detach_space

        def change(space_id):
            detach(space_id)
            content.write_bytes(b"arrived")

        monkeypatch.setattr(runtime, "_detach_space", change)
        with pytest.raises(OrgFsError) as refused:
            runtime.purge_space(sid)
        assert refused.value.details["reason"] == "unreadable-acl-binding"
    else:
        def interrupt(*args):
            raise OSError("interrupted before deletion")

        with monkeypatch.context() as fault:
            fault.setattr(runtime, "_retire_space_directory", interrupt)
            with pytest.raises(OrgFsError, match="space-purge-incomplete"):
                runtime.purge_space(sid)
        member.close()
        content.write_bytes(b"arrived")
        runtime = member.open()
    assert not runtime._intent_path(sid).exists()
    assert sid not in runtime._purging_spaces
    assert not runtime._intent_path(other).exists()
    assert snapshot(path) == before
    assert snapshot(other_path) == {**other_before, "docs/arrived": b"arrived"}


def test_delivered_and_undelivered_local_write_both_refuse(tmp_path):
    peers = Peers(tmp_path / "peers")
    try:
        owner = peers.add("node-a", "user:a")
        member = peers.add("node-b", "user:b")
        sid = owner.fs.create_space("team").space_id
        owner.fs.invite(sid, member.author, "rw")
        member.fs.join(sid)
        path = member.spaces_root / sid
        peers.disconnect(member)
        member.fs.mkdir(sid, "offline")
        with pytest.raises(OrgFsError, match="unknown-doc"):
            owner.fs.stat(sid, "offline")
        saved = tmp_path / "before-delivery"
        shutil.copytree(path, saved)
        peers.reconnect(member)
        owner.sync(sid).sync_from(member.node_id)
        assert owner.fs.stat(sid, "offline").kind == "dir"
        assert snapshot(path) == snapshot(saved)
        for delivered in (True, False):
            member.close()
            if not delivered:
                shutil.rmtree(path)
                shutil.copytree(saved, path)
            (path / "space.json").unlink()
            _assert_refused(member.open(), sid, path, "local-tree-author")
    finally:
        peers.close()


def test_owner_reauthoring_a_row_does_not_allow_purging_the_only_blob(tmp_path, monkeypatch):
    peers = Peers(tmp_path / "peers")
    try:
        owner = peers.add("node-a", "user:a")
        member = peers.add("node-b", "user:b")
        sid = owner.fs.create_space("team").space_id
        owner.fs.invite(sid, member.author, "rw")
        member.fs.join(sid)
        peers.disconnect(member)
        payload = b"only on the member"
        stored = member.fs.write_bytes(sid, "local.bin", payload)
        key = KeySpace().orgfs_blob(stored.blob_hash)
        query = FakeSession.query

        def no_blob_delivery(session, expression, body, **kwargs):
            if session.node == owner.node_id and expression == key:
                return []
            return query(session, expression, body, **kwargs)

        monkeypatch.setattr(FakeSession, "query", no_blob_delivery)
        peers.reconnect(member)
        owner.sync(sid).sync_from(member.node_id)
        assert owner.fs.stat(sid, "local.bin").blob_hash == stored.blob_hash
        assert not owner.runtime.blobs.contains(stored.blob_hash)
        owner.fs.remove(sid, "local.bin")
        path = member.spaces_root / sid

        def check_replaced():
            member.sync(sid).sync_from(owner.node_id)
            _, tree = member.runtime._preview_catalog(path)
            row = tree.materialize()[stored.node_id]
            assert row_author(row) == owner.author and row["deleted"]
            assert row["blob_hash"] == stored.blob_hash

        eventually(check_replaced)
        assert list((path / "docs").iterdir()) == []
        assert member.runtime.blobs.get(sid, stored.blob_hash) == payload
        member.close()
        (path / "space.json").unlink()
        runtime = member.open()
        _assert_refused(runtime, sid, path, "local-content")
        assert runtime.blobs.get(sid, stored.blob_hash) == payload
        assert not owner.runtime.blobs.contains(stored.blob_hash)
    finally:
        peers.close()
