"""Recover space lifecycle records without losing another replica."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
from threading import Event
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.runtime import OrgFsRuntime
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.create_retry.support import space_path
from tests.daemon.orgfs.known_spaces.support import seed_inventory
from tests.daemon.orgfs.runtime_state.support import Peers, create_listed_space, snapshot


@pytest.mark.parametrize("operation", ["startup", "create", "join", "purge"])
def test_orphan_kept_marker_does_not_fence_absent_uuid(tmp_path, runtime, monkeypatch, operation):
    sid = str(uuid4())
    home = tmp_path / "home"
    path = space_path(home, sid)
    marker = path.with_name(f".join-kept-{sid}")
    path.parent.mkdir(parents=True)
    marker.write_text("{}")

    def fail(_runtime, space_id):
        assert space_id == sid
        raise PermissionError("injected orphan marker unlink failure")

    with monkeypatch.context() as fault:
        fault.setattr(OrgFsRuntime, "_remove_kept_join_marker", fail)
        node = runtime(home)
    assert marker.is_file()
    with pytest.raises(OrgFsError) as refused:
        node.facade.space_meta(sid)
    assert refused.value.details["reason"] == "orphan-kept-marker"
    if operation == "startup":
        node.close()
        node = runtime(home)
    elif operation == "join":
        with pytest.raises(OrgFsError) as rejected:
            node.join(sid)
        assert rejected.value.code == "no-holder-online"
    elif operation == "purge":
        assert node.purge_space(sid)["purged"] is False
    if operation != "create":
        assert not marker.exists()
        with pytest.raises(OrgFsError) as missing:
            node.facade.space_meta(sid)
        assert missing.value.code == "unknown-space"
    assert node.facade.create_space("reused", space_id=sid).space_id == sid
    assert not marker.exists()


@pytest.mark.parametrize("operation", ["create", "join", "purge"])
def test_absent_orphan_marker_clears_its_startup_refusal(tmp_path, runtime, monkeypatch, operation):
    sid = str(uuid4())
    home = tmp_path / "home"
    path = space_path(home, sid)
    marker = path.with_name(f".join-kept-{sid}")
    marker.parent.mkdir(parents=True)
    marker.write_text("{}")
    sync_directory = OrgFsRuntime._fsync_directory

    def fail_after_unlink(directory):
        if directory == marker.parent and not marker.exists():
            raise OSError("injected directory fsync failure after orphan marker unlink")
        sync_directory(directory)

    with monkeypatch.context() as fault:
        fault.setattr(OrgFsRuntime, "_fsync_directory", staticmethod(fail_after_unlink))
        node = runtime(home)
    assert not marker.exists()
    with pytest.raises(OrgFsError) as refused:
        node.facade.space_meta(sid)
    assert refused.value.details["reason"] == "orphan-kept-marker"

    if operation == "create":
        assert node.facade.create_space("reused", space_id=sid).space_id == sid
    elif operation == "join":
        with pytest.raises(OrgFsError) as no_holder:
            node.join(sid)
        assert no_holder.value.code == "no-holder-online"
    else:
        assert node.purge_space(sid)["purged"] is False
    assert not node.facade.has_refused_space(sid)


@pytest.mark.parametrize("layout", ["unfinished-join", "missing-owner"])
@pytest.mark.parametrize("step", ["rename", "remove"])
def test_startup_isolates_an_unfinished_space_whose_discard_fails(tmp_path, runtime, monkeypatch, layout, step):
    """The space is taken off the list because it stands for one that never was complete."""
    home = tmp_path / "home"
    node = runtime(home)
    healthy = node.facade.create_space("healthy")
    node.facade.write_text(healthy.space_id, "readable.md", "healthy data")
    if layout == "unfinished-join":
        node.close()
        node = runtime(home, author="user:remote")
    sid = node.facade.create_space("unfinished").space_id
    path = space_path(home, sid)
    retired = path.with_name(f".discard-{sid}")
    node.close()
    if layout == "unfinished-join":
        (path / "join.pending").write_text("{}")
    else:
        for name in ("meta.state", "meta.delta", "tree.state", "tree.delta"):
            (path / name).unlink(missing_ok=True)
    seed_inventory(home, healthy.space_id, replace=True)
    before = snapshot(path)
    replace, remove = os.replace, shutil.rmtree

    def deny_rename(source, target, *args, **kwargs):
        if source == path and target == retired:
            raise PermissionError("injected failure to retire unfinished space")
        return replace(source, target, *args, **kwargs)

    def deny_remove(target, *args, **kwargs):
        if target == retired:
            raise PermissionError("injected failure to remove unfinished space")
        return remove(target, *args, **kwargs)

    with monkeypatch.context() as fault:
        if step == "rename":
            fault.setattr(os, "replace", deny_rename)
        else:
            fault.setattr(shutil, "rmtree", deny_remove)
        node = runtime(home)
        assert node.facade.spaces() == (healthy,)
        assert node.facade.read_text(healthy.space_id, "readable.md")[0] == "healthy data"
        with pytest.raises(OrgFsError) as refused:
            node.facade.space_meta(sid)
        assert (refused.value.code, refused.value.details["reason"]) == ("unavailable", "space-discard-incomplete")
        assert snapshot(path if step == "rename" else retired) == before
    node.close()
    node = runtime(home)
    assert node.facade.spaces() == (healthy,)
    assert not node.facade.has_refused_space(sid)
    assert not path.exists() and not retired.exists()


@pytest.mark.parametrize("kind", ["dangling-link", "directory-link", "file", "unreadable"])
def test_uncertain_orphan_keeps_marker(tmp_path, runtime, monkeypatch, kind):
    sid = str(uuid4())
    home = tmp_path / "home"
    node = runtime(home)
    path = space_path(home, sid)
    marker = path.with_name(f".join-kept-{sid}")
    path.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}")
    external = tmp_path / "external"
    if kind == "directory-link":
        external.mkdir()
        (external / "copy").write_bytes(b"keep me")
    if kind.endswith("link"):
        path.symlink_to(external, target_is_directory=True)
    elif kind == "file":
        path.write_bytes(b"keep me")
    lstat = os.lstat

    def deny(candidate, *args, **kwargs):
        if kind == "unreadable" and candidate == path.parent:
            raise PermissionError("injected unreadable parent")
        return lstat(candidate, *args, **kwargs)

    node.close()
    with monkeypatch.context() as fault:
        fault.setattr(os, "lstat", deny)
        node = runtime(home)
        for operation in (lambda: node.facade.create_space("reused", space_id=sid),
                          lambda: node.join(sid), lambda: node.purge_space(sid)):
            with pytest.raises(OrgFsError) as refused:
                operation()
            assert refused.value.code in {"content-pending", "unsafe-space-path"}
            assert marker.read_text() == "{}"
    if kind.endswith("link"):
        assert path.is_symlink()
    if kind == "directory-link":
        assert (external / "copy").read_bytes() == b"keep me"
    if kind == "file":
        assert path.read_bytes() == b"keep me"


def test_kept_replica_under_linked_parent_is_not_reopened(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("preserved").space_id
    node.facade.write_text(sid, "keep.md", "only copy")
    node.close()
    path = space_path(home, sid)
    marker = path.with_name(f".join-kept-{sid}")
    marker.write_text("{}")
    before = snapshot(path.parent)
    external = tmp_path / "spaces"
    path.parent.rename(external)
    path.parent.symlink_to(external, target_is_directory=True)
    node = runtime(home)
    assert node.facade.spaces() == ()
    with pytest.raises(OrgFsError) as refused:
        node.facade.space_meta(sid)
    assert refused.value.code == "content-pending"
    assert snapshot(external) == before
    assert path.parent.is_symlink()


@pytest.mark.parametrize("operation", ["create", "join", "operator"])
def test_retry_failed_discard_in_same_runtime(tmp_path, runtime, monkeypatch, operation):
    """The start could not finish the discard, so the space stays listed until it is purged."""
    home = tmp_path / "home"
    node = runtime(home)
    sid = create_listed_space(node, "lost")
    node.close()
    path = space_path(home, sid)
    retired = path.with_name(f".discard-{sid}")
    path.rename(retired)
    remove = OrgFsRuntime._remove_fenced_tree

    def fail(node, fence, target_id):
        if fence.path == retired:
            raise PermissionError("blocked discard")
        return remove(node, fence, target_id)

    before = snapshot(retired)
    with monkeypatch.context() as fault:
        fault.setattr(OrgFsRuntime, "_remove_fenced_tree", fail)
        node = runtime(home)
        with pytest.raises(OrgFsError) as blocked:
            node.facade.create_space("retry", space_id=sid)
        assert blocked.value.details["reason"] == "space-discard-incomplete"
        assert snapshot(retired) == before
    assert sid in node._failed_discards
    if operation == "operator":
        shutil.rmtree(retired)
    with pytest.raises(OrgFsError) as listed:
        node.join(sid) if operation == "join" else node.facade.create_space("retry", space_id=sid)
    assert listed.value.details["reason"] == "space-inventory-unavailable"
    assert not retired.exists()
    assert sid not in node._failed_discards
    assert node.purge_space(sid)["purged"]
    if operation == "join":
        with pytest.raises(OrgFsError) as rejected:
            node.join(sid)
        assert rejected.value.code == "no-holder-online"
    assert node.facade.create_space("retry", space_id=sid).space_id == sid


@pytest.mark.parametrize("layout", [
    "ownerless", "kept", "shared", "replacement", "kept-replacement",
    "refused-shared", "refused-unrelated", "unreadable-unrelated",
])
@pytest.mark.parametrize("pending_directory_purge", [False, True])
def test_departure_replays_with_ownerless_acl(tmp_path, monkeypatch, layout, pending_directory_purge):
    peers = Peers(tmp_path)
    try:
        owner = peers.add("owner", "user:owner")
        member = peers.add("member", "user:member")
        sid = str(uuid4())
        directory = owner.fs.create_space(f"group-{sid}", space_id=sid)
        acl = owner.fs.create_space("acl").space_id
        owner.fs.update_space_meta(sid, {"aclSpaceId": acl})
        for space_id in (sid, acl):
            owner.fs.invite(space_id, member.author, "rw")
            owner.sync(space_id)
            member.fs.join(space_id)
        owner.close()
        member.fs.write_text(acl, "local.md", "only local ACL content")
        runtime = member.runtime
        receipt = runtime._member_departure_path(sid)
        discard = runtime._discard_member_replica
        readback = runtime._space_purge_readback

        def interrupt(space_id, **kwargs):
            if space_id == acl:
                raise OSError("injected departure interruption")
            discard(space_id, **kwargs)

        def interrupt_purge(space_id):
            assert space_id == sid
            readback(space_id)
            raise OSError("injected departure interruption")

        with monkeypatch.context() as fault:
            if pending_directory_purge:
                fault.setattr(runtime, "_space_purge_readback", interrupt_purge)
            else:
                fault.setattr(runtime, "_discard_member_replica", interrupt)
            with pytest.raises(OSError, match="injected departure interruption"):
                runtime.discard_member_replicas(directory.name, sid, acl, expected_owner=owner.author, operation_id="op")
        assert not json.loads(receipt.read_text()).get("complete")
        assert runtime._intent_path(sid).exists() is pending_directory_purge
        other_path = None
        if layout in {"shared", "refused-shared", "refused-unrelated", "unreadable-unrelated"}:
            other_id = str(uuid4())
            member.fs.create_space(f"group-{other_id}", space_id=other_id)
            other_acl = acl if layout in {"shared", "refused-shared"} else str(uuid4())
            member.fs.update_space_meta(other_id, {"aclSpaceId": other_acl})
            other_path = space_path(member.state_dir, other_id)
        member.close()
        if layout.startswith("refused-"):
            (other_path / "admission.json").write_bytes(b"{")
        if layout == "unreadable-unrelated":
            meta = other_path / "meta.delta"
            saved_meta = meta.read_bytes()
            meta.write_bytes(b"invalid metadata")
        acl_path = space_path(member.state_dir, acl)
        for filename in ("meta.state", "meta.delta"):
            (acl_path / filename).unlink(missing_ok=True)
        assert any((acl_path / "docs").iterdir())
        marker = acl_path.with_name(f".join-kept-{acl}")
        if layout in {"kept", "kept-replacement"}:
            marker.write_text("{}")
        if layout in {"replacement", "kept-replacement"}:
            replacement = peers.add("replacement", "user:replacement")
            replacement.fs.create_space("acl", space_id=acl)
            replacement.close()
            shutil.copy2(space_path(replacement.state_dir, acl) / "meta.delta", acl_path / "meta.delta")
        before = snapshot(acl_path)
        other_before = snapshot(other_path) if other_path is not None else None
        member.open()
        if layout in {"refused-shared", "refused-unrelated", "unreadable-unrelated"}:
            assert member.fs.has_refused_space(other_id)
            assert snapshot(other_path) == other_before
        if layout in {"refused-shared", "unreadable-unrelated"}:
            assert not json.loads(receipt.read_text()).get("complete")
            assert not member.runtime._intent_path(acl).exists()
            assert snapshot(acl_path) == before
            if layout == "refused-shared":
                return
            member.close()
            meta.write_bytes(saved_meta)
            member.open()
        if layout == "kept-replacement":
            assert member.fs.has_refused_space(acl)
            assert marker.read_text() == "{}"
        if layout in {"shared", "replacement", "kept-replacement"}:
            assert not json.loads(receipt.read_text()).get("complete")
            assert not member.runtime._intent_path(acl).exists()
            assert snapshot(acl_path) == before
            return
        assert json.loads(receipt.read_text())["complete"] is True
        assert not acl_path.exists()
        assert not marker.exists()
        assert not member.runtime._intent_path(sid).exists()
        assert member.fs.has_refused_space(acl)
        with pytest.raises(OrgFsError) as blocked:
            member.fs.create_space("reused", space_id=acl)
        assert blocked.value.code == "content-pending"
        member.close()
        member.open()
        assert member.fs.create_space("reused", space_id=acl).space_id == acl
        with pytest.raises(OrgFsError) as refused:
            member.fs.create_space(directory.name, space_id=sid)
        assert refused.value.code == "unknown-space"
    finally:
        peers.close()


@pytest.mark.parametrize("operation", ["join", "create"])
def test_failed_discard_hides_coexisting_replica_until_retry(tmp_path, runtime, monkeypatch, operation):
    home = tmp_path / "home"
    node = runtime(home)
    original = node.facade.create_space("original")
    sid = original.space_id
    node.facade.write_text(sid, "keep.md", "active copy")
    node.close()
    path = space_path(home, sid)
    retired = path.with_name(f".discard-{sid}")
    retired.mkdir()
    (retired / "old").write_bytes(b"discarded copy")
    before = snapshot(path)
    remove = OrgFsRuntime._remove_fenced_tree

    def fail(node, fence, target_id):
        if fence.path == retired:
            raise PermissionError("blocked discard")
        return remove(node, fence, target_id)

    with monkeypatch.context() as fault:
        fault.setattr(OrgFsRuntime, "_remove_fenced_tree", fail)
        node = runtime(home)
    assert node.facade.spaces() == ()
    with pytest.raises(OrgFsError) as refused:
        node.facade.space_meta(sid)
    assert refused.value.details["reason"] == "space-discard-incomplete"
    assert snapshot(path) == before
    if operation == "join":
        assert node.facade.join(sid) == original
    else:
        assert node.facade.create_space(original.name, space_id=sid) == original
    assert node.facade.read_text(sid, "keep.md")[0] == "active copy"
    assert not node.facade.has_refused_space(sid)
    assert not retired.exists() and sid not in node._failed_discards


@pytest.mark.parametrize("operation", ["join", "create"])
@pytest.mark.parametrize("layout", ["fresh-marker", "empty-v3", "two-directories"])
def test_retry_discards_uninitialized_space_without_restart(tmp_path, runtime, monkeypatch, operation, layout):
    home = tmp_path / "home"
    sid = str(uuid4())
    path = space_path(home, sid)
    retired = path.with_name(f".discard-{sid}")
    if layout == "empty-v3":
        node = runtime(home)
        node._open_store(sid, True)
        node.close()
    else:
        path.mkdir(parents=True)
        if layout == "fresh-marker":
            (path / "join.pending").write_text("{}")
        else:
            retired.mkdir()
            (retired / "old").write_bytes(b"prior retirement")
    replace, remove = os.replace, shutil.rmtree

    def deny_rename(source, target, *args, **kwargs):
        if source == path and target == retired:
            raise PermissionError("blocked retirement rename")
        return replace(source, target, *args, **kwargs)

    def deny_remove(target, *args, **kwargs):
        if target == retired:
            raise PermissionError("blocked retirement removal")
        return remove(target, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(os, "replace", deny_rename)
        if layout == "two-directories":
            fault.setattr(shutil, "rmtree", deny_remove)
        node = runtime(home)
    assert path.is_dir() and node.facade.has_refused_space(sid)
    if operation == "join":
        with pytest.raises(OrgFsError) as no_holder:
            node.facade.join(sid)
        assert no_holder.value.code == "no-holder-online"
        assert not path.exists()
    else:
        assert node.facade.create_space("new", space_id=sid).space_id == sid
        assert not (path / "join.pending").exists()
    assert not retired.exists() and not node.facade.has_refused_space(sid)


@pytest.mark.parametrize("intent", [False, True])
def test_purge_refuses_unfinished_retirement(tmp_path, runtime, intent):
    node = runtime(tmp_path / "home")
    sid = str(uuid4())
    retired = node._spaces_root / f".discard-{sid}"
    retired.mkdir(parents=True)
    (retired / "file").write_bytes(b"untouched")
    if intent:
        node._write_space_purge_intent(sid, "detached")
    with pytest.raises(OrgFsError) as refused:
        node.purge_space(sid)
    assert refused.value.details["reason"] == "space-discard-incomplete"
    assert snapshot(retired) == {"file": b"untouched"}
    assert node._intent_path(sid).exists() is intent


def test_explicit_create_retries_retirement_beside_resident_space(tmp_path, runtime, monkeypatch):
    node = runtime(tmp_path / "home")
    original = node.facade.create_space("original")
    sid = original.space_id
    node.facade.write_text(sid, "keep.md", "active copy")
    path = node._spaces_root / sid
    retired = path.with_name(f".discard-{sid}")
    retired.mkdir()
    (retired / "old").write_bytes(b"old copy")
    remove = node._remove_fenced_tree

    def fail(fence, space_id):
        if fence.path == retired:
            raise PermissionError("blocked discard")
        return remove(fence, space_id)

    with monkeypatch.context() as fault:
        fault.setattr(node, "_remove_fenced_tree", fail)
        with pytest.raises(OrgFsError) as refused:
            node.facade.create_space(original.name, space_id=sid)
        assert refused.value.details["reason"] == "space-discard-incomplete"
    assert node.facade.create_space(original.name, space_id=sid) == original
    assert not retired.exists()
    assert node.facade.read_text(sid, "keep.md")[0] == "active copy"


def test_discard_retires_earlier_leftover_before_renaming(tmp_path, runtime):
    node = runtime(tmp_path / "home")
    sid = str(uuid4())
    path = node._spaces_root / sid
    retired = path.with_name(f".discard-{sid}")
    path.mkdir(parents=True)
    retired.mkdir()
    (path / "new").write_bytes(b"newer incomplete join")
    (retired / "old").write_bytes(b"earlier incomplete join")
    node._discard_space_directory(sid)
    assert not path.exists() and not retired.exists()


def test_closing_stale_store_keeps_replacement_registered(tmp_path, runtime):
    node = runtime(tmp_path / "home")
    sid = str(uuid4())
    stale = node._open_store(sid, True)
    replacement = node._open_store(sid, False)
    node._close_unloaded_store(stale)
    assert node.stores.get(sid) is replacement
    assert replacement.load("tree") is None


@pytest.mark.parametrize("layout", ["docs-only", "dual-marker", "complete-kept"])
def test_live_unopened_replica_is_never_reinitialized(tmp_path, runtime, layout):
    source = runtime(tmp_path / "source")
    original = source.facade.create_space("original")
    sid = original.space_id
    source.facade.write_text(sid, "keep.md", "only copy")
    source.close()
    node = runtime(tmp_path / "destination")
    path = node._spaces_root / sid
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source._spaces_root / sid, path)
    if layout == "docs-only":
        for metadata in path.iterdir():
            if metadata.is_file():
                metadata.unlink()
    else:
        (path.parent / f".join-kept-{sid}").write_text("{}")
    if layout == "dual-marker":
        (path / "join.pending").write_text("{}")
    before = snapshot(path)
    assert sid not in node.facade._refused_spaces
    if layout == "complete-kept":
        with pytest.raises(OrgFsError) as refused:
            node.facade.create_space(original.name, space_id=sid)
        assert refused.value.code == "content-pending"
    else:
        with pytest.raises(OrgFsError) as refused:
            node.join(sid)
        assert refused.value.code == "no-holder-online"
    assert snapshot(path) == before


def test_join_rechecks_retirement_after_holder_lookup(tmp_path, runtime, monkeypatch):
    node = runtime(tmp_path / "home")
    sid = str(uuid4())
    retired = node._spaces_root / f".discard-{sid}"

    def holders():
        retired.mkdir(parents=True)
        (retired / "file").write_bytes(b"untouched")
        return ("node-other",)

    def no_fill(*args):
        pytest.fail("join opened a store while retirement was pending")

    monkeypatch.setattr(node, "_holder_candidates", holders)
    monkeypatch.setattr(node, "_fill_joined_space", no_fill)
    with pytest.raises(OrgFsError) as refused:
        node.join(sid)
    assert refused.value.details["reason"] == "space-discard-incomplete"
    assert snapshot(retired) == {"file": b"untouched"}
    assert not (node._spaces_root / sid).exists()


def test_join_holds_space_lock_from_open_to_marker(tmp_path, runtime, monkeypatch):
    node = runtime(tmp_path / "home")
    sid = str(uuid4())
    paused, release = Event(), Event()
    marker = node._write_join_marker

    def pause(space_id, *, preserve=False):
        assert space_id == sid
        paused.set()
        assert release.wait(10)
        marker(space_id, preserve=preserve)

    def no_holder(*args):
        raise OrgFsError("no-holder-online")

    monkeypatch.setattr(node, "_holder_candidates", lambda: ("node-other",))
    monkeypatch.setattr(node, "_fill_joined_space", no_holder)
    monkeypatch.setattr(node, "_write_join_marker", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        joining = pool.submit(node.join, sid)
        try:
            assert paused.wait(10)
            lock = node.facade._space_lock(sid)
            acquired = lock.acquire(blocking=False)
            if acquired:
                lock.release()
            assert not acquired
        finally:
            release.set()
        with pytest.raises(OrgFsError) as refused:
            joining.result(timeout=10)
        assert refused.value.code == "no-holder-online"
