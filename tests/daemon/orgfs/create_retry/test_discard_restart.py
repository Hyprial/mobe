"""An interrupted discard must never be mistaken for unconfirmed user data."""

import errno
import os
from functools import wraps
from multiprocessing import get_context
from pathlib import Path
import shutil
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.runtime import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.batch_commit.support import open_runtime
from tests.daemon.orgfs.known_spaces.support import seed_inventory
from tests.daemon.orgfs.runtime_state.support import snapshot

from .support import space_path


def _discard_and_exit(home, sid, point):
    replace = os.replace
    unlink = os.unlink
    rmdir = os.rmdir
    rmtree = shutil.rmtree
    fsync_directory = OrgFsRuntime._fsync_directory
    path = space_path(home, sid)
    retired = None
    removed_entries = 0

    def renamed(source, destination, *args, **kwargs):
        nonlocal retired
        replace(source, destination, *args, **kwargs)
        if Path(source) == path:
            retired = Path(destination)
            if point == "rename":
                os._exit(83)

    def synced(directory):
        fsync_directory(directory)
        if retired is not None and directory == path.parent:
            step = "sync-rename" if retired.exists() else "sync-removal"
            if point == step:
                os._exit(83)

    def removed(remove, target, *args, **kwargs):
        nonlocal removed_entries
        remove(target, *args, **kwargs)
        removed_entries += 1
        if removed_entries == point:
            os._exit(83)

    def removing(target, *args, **kwargs):
        if Path(target) not in (path, retired):
            return rmtree(target, *args, **kwargs)
        os.unlink = lambda entry, *a, **kw: removed(unlink, entry, *a, **kw)
        os.rmdir = lambda entry, *a, **kw: removed(rmdir, entry, *a, **kw)
        try:
            return rmtree(target, *args, **kwargs)
        finally:
            os.unlink = unlink
            os.rmdir = rmdir

    os.replace = renamed
    shutil.rmtree = removing
    OrgFsRuntime._fsync_directory = staticmethod(synced)
    open_runtime(home)


@pytest.mark.parametrize("point", ["rename", "sync-rename", *range(1, 8), "sync-removal"])
def test_startup_finishes_discard_after_each_step(tmp_path, runtime, point):
    """The space is taken off the list because it stands for one that never was complete."""
    sid = str(uuid4())
    home = tmp_path / "home"
    node = runtime(home, author="user:remote")
    node.facade.create_space("first", space_id=sid)
    node.facade.write_text(sid, "body.md", "body")
    node.close()
    path = space_path(home, sid)
    (path / "join.pending").write_text("{}")
    seed_inventory(home, replace=True)
    assert len(snapshot(path)) == 6
    child = get_context("spawn").Process(target=_discard_and_exit, args=(home, sid, point))
    child.start()
    try:
        child.join(20)
        assert child.exitcode == 83
    finally:
        if child.is_alive():
            child.kill()
            child.join(5)
        child.close()
    restarted = runtime(home)
    assert list(path.parent.iterdir()) == []
    assert restarted.facade.create_space("second", space_id=sid).name == "second"


@pytest.mark.parametrize("marked", [False, True])
def test_create_keeps_docs_without_catalog(tmp_path, runtime, marked):
    sid = str(uuid4())
    home = tmp_path / "home"
    node = runtime(home)
    node.facade.create_space("first", space_id=sid)
    node.facade.write_text(sid, "body.md", "body")
    node.close()
    path = space_path(home, sid)
    for file in path.glob("*.delta"):
        file.unlink()
    if not marked:
        (path / "space.json").unlink()
    before = snapshot(path)
    node = runtime(tmp_path / "retry")
    live = space_path(tmp_path / "retry", sid)
    live.parent.mkdir(parents=True, exist_ok=True)
    path.rename(live)
    with pytest.raises(OrgFsError) as error:
        node.facade.create_space("first", space_id=sid)
    assert error.value.code == "content-pending"
    assert snapshot(live) == before
    node.close()
    node = runtime(tmp_path / "retry")
    assert node.facade.spaces() == ()
    assert snapshot(live) == before


@pytest.mark.parametrize("operation", ["lookup", "member-departure"])
def test_kept_space_reports_refusal_with_next_step(tmp_path, runtime, operation):
    sid = str(uuid4())
    home = tmp_path / "home"
    node = runtime(home)
    node.facade.create_space("first", space_id=sid)
    node.close()
    path = space_path(home, sid)
    (path / "meta.delta").unlink()
    before = snapshot(path)
    node = runtime(home)
    with pytest.raises(OrgFsError) as rejected:
        if operation == "lookup":
            node.facade.space_meta(sid)
        else:
            node._discard_member_replica(sid)
    assert rejected.value.code == "content-pending"
    assert "join" in rejected.value.message.lower()
    assert snapshot(path) == before


def test_create_reports_unreadable_tree(tmp_path, runtime, monkeypatch):
    sid = str(uuid4())
    home = tmp_path / "home"
    source = runtime(tmp_path / "source")
    source.facade.create_space("first", space_id=sid)
    source.close()
    node = runtime(home)
    path = space_path(home, sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    space_path(tmp_path / "source", sid).rename(path)
    before = snapshot(path)
    read = Path.read_bytes

    def deny_tree(file):
        if file == path / "tree.delta":
            raise PermissionError(errno.EACCES, "unreadable", file)
        return read(file)

    with monkeypatch.context() as fault:
        fault.setattr(Path, "read_bytes", deny_tree)
        with pytest.raises(OrgFsError) as refused:
            node.facade.create_space("first", space_id=sid)
    assert refused.value.code == "unavailable"
    assert refused.value.details["reason"] == "space-unreadable"
    assert snapshot(path) == before


@pytest.mark.parametrize("obstruction", ["permission", "symlink"])
def test_failed_discard_resume_does_not_stop_other_spaces(tmp_path, runtime, monkeypatch, obstruction):
    home = tmp_path / "home"
    first = runtime(home)
    lost = first.facade.create_space("lost")
    healthy = first.facade.create_space("healthy")
    first.close()
    target = space_path(home, lost.space_id)
    retired = target.with_name(f".discard-{lost.space_id}")
    outside = tmp_path / "outside"
    if obstruction == "symlink":
        target.rename(outside)
        retired.symlink_to(outside, target_is_directory=True)
    else:
        target.rename(retired)
    before = snapshot(retired)
    expected = OrgFsRuntime._remove_fenced_tree

    def deny(runtime, fence, space_id):
        if fence.path == retired:
            raise PermissionError("injected discard cleanup failure")
        expected(runtime, fence, space_id)

    events = []
    with monkeypatch.context() as fault:
        fault.setattr(OrgFsRuntime, "_log", lambda _node, level, event, **fields: events.append((level, event, fields)))
        if obstruction == "permission":
            fault.setattr(OrgFsRuntime, "_remove_fenced_tree", deny)
        restarted = runtime(home)
        assert any(
            level == "warn" and event == "orgfs.space.discard-resume-failed" and fields["spaceId"] == lost.space_id
            for level, event, fields in events
        )
        assert restarted.facade.spaces() == (healthy,)
        assert snapshot(retired) == before
        for operation in (lambda: restarted.facade.space_meta(lost.space_id),
                          lambda: restarted.facade.create_space("again", space_id=lost.space_id),
                          lambda: restarted.join(lost.space_id),
                          lambda: restarted.purge_space(lost.space_id)):
            with pytest.raises(OrgFsError) as refused:
                operation()
            assert refused.value.code == "unavailable"
            assert refused.value.details["reason"] == "space-discard-incomplete"
    restarted.close()
    if obstruction == "symlink":
        assert snapshot(outside) == before
        retired.unlink()
        outside.rename(retired)
    recovered = runtime(home)
    assert not retired.exists()
    assert recovered.facade.create_space("again", space_id=lost.space_id).name == "again"


@pytest.mark.parametrize("interrupted", [False, True])
def test_completed_purge_removes_kept_marker_before_intent(tmp_path, runtime, monkeypatch, interrupted):
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("first").space_id
    target = space_path(home, sid)
    marker = target.with_name(f".join-kept-{sid}")
    marker.write_text("{}")
    intent = node._intent_path(sid)
    if interrupted:
        unlink = Path.unlink

        def stop_before_intent_unlink(path, *args, **kwargs):
            if path == intent:
                assert not marker.exists()
                raise OSError("injected stop before intent removal")
            return unlink(path, *args, **kwargs)

        with monkeypatch.context() as fault:
            fault.setattr(Path, "unlink", stop_before_intent_unlink)
            with pytest.raises(OrgFsError) as stopped:
                node.purge_space(sid)
        assert stopped.value.code == "space-purge-incomplete"
        assert intent.exists()
    else:
        assert node.purge_space(sid)["purged"] is True
    assert not target.exists()
    assert not marker.exists()
    node.close()
    node = runtime(home)
    assert not intent.exists()
    assert not marker.exists()
    assert node.facade.create_space("second", space_id=sid).name == "second"
    node.facade.write_text(sid, "fresh.md", "fresh replica")
    assert node.facade.read_text(sid, "fresh.md")[0] == "fresh replica"


def test_docs_only_refusal_recommends_restore_or_explicit_purge(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("first").space_id
    node.facade.write_text(sid, "only.md", "only copy")
    node.close()
    path = space_path(home, sid)
    catalog = {name: (path / name).read_bytes() for name in ("space.json", "meta.delta", "tree.delta")}
    for name in catalog:
        (path / name).unlink()
    before = snapshot(path)
    node = runtime(home)
    with pytest.raises(OrgFsError) as denied:
        node.facade.space_meta(sid)
    assert denied.value.code == "content-pending"
    before_purge, _, after_purge = denied.value.message.partition("After purging, ")
    assert "join" not in before_purge.lower()
    assert "restore" in before_purge.lower()
    assert "mobe org fs purge run <uuid>" in before_purge
    assert after_purge == "joining again may require a new invitation."
    assert snapshot(path) == before
    node.close()
    for name, data in catalog.items():
        (path / name).write_bytes(data)
    node = runtime(home)
    assert node.facade.read_text(sid, "only.md")[0] == "only copy"


def _exit_after_startup_load(home, sid):
    load = LocalOrgFs.load_space

    @wraps(load)
    def load_and_exit(facade, space_id):
        info = load(facade, space_id)
        if space_id == sid:
            assert info in facade.spaces()
            os._exit(84)
        return info

    LocalOrgFs.load_space = load_and_exit
    open_runtime(home)


def test_killed_after_startup_opens_replica_before_removing_marker(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    original = node.facade.create_space("first")
    sid = original.space_id
    node.facade.write_text(sid, "only.md", "one copy")
    node.close()
    target = space_path(home, sid)
    marker = target.with_name(f".join-kept-{sid}")
    marker.write_text("{}")
    worker = get_context("spawn").Process(target=_exit_after_startup_load, args=(home, sid))
    worker.start()
    try:
        worker.join(20)
        assert worker.exitcode == 84
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join(5)
        worker.close()
    assert marker.exists()
    node = runtime(home)
    assert node.facade.create_space("first", space_id=sid) == original
    assert node.facade.read_text(sid, "only.md")[0] == "one copy"
    assert not marker.exists()
