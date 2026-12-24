"""Local purge recovery and refusal policy for synthesized catalog leftovers."""

import errno
from itertools import product
from pathlib import Path
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.kernel import link_directory
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.create_retry.support import space_path
from tests.daemon.orgfs.runtime_state.support import snapshot


@pytest.mark.parametrize(("keep_json", "keep_meta", "keep_docs"), [
    (keep_json, keep_meta, keep_docs)
    for keep_json, keep_meta, keep_docs in product((False, True), repeat=3)
    if not (keep_json and keep_meta)
])
def test_catalog_leftover_from_local_space_keeps_local_writes(tmp_path, runtime, keep_json, keep_meta, keep_docs):
    sid = str(uuid4())
    node = runtime(tmp_path)
    node.facade.create_space("my space", space_id=sid)
    node.close()
    path = space_path(tmp_path, sid)
    if not keep_json:
        (path / "space.json").unlink()
    if not keep_meta:
        (path / "meta.delta").unlink()
    if not keep_docs:
        (path / "docs").rmdir()
    before = snapshot(path)

    node = runtime(tmp_path)
    assert node.facade.has_refused_space(sid)
    with pytest.raises(OrgFsError) as refused:
        node.facade.space_meta(sid)
    reason = "owner-metadata-missing" if keep_json else "unknown-space-json"
    assert refused.value.details["reason"] == reason
    assert snapshot(path) == before
    with pytest.raises(OrgFsError) as purge_refused:
        node.purge_space(sid)
    assert purge_refused.value.details["reason"] == "local-tree-author"
    assert node.facade.has_refused_space(sid)
    assert snapshot(path) == before
    assert not node._intent_path(sid).exists()
    assert "Purge runs only if its safety checks pass" in refused.value.message
    assert "mobe log --event orgfs.space" in refused.value.message
    assert "mobe org fs purge run <uuid>" in refused.value.message


@pytest.mark.parametrize(("problem", "reason"), [
    ("organization", "org-not-deleted"),
    ("bound-acl", "org-not-deleted"),
    ("bound-acl-refused-directory", "org-not-deleted"),
    ("io", "unreadable-purge-metadata"),
    ("symlink", "unsafe-ancestry"),
    ("repaired", "unreadable-purge-metadata"),
    ("mismatched-uuid", "space-id-mismatch"),
])
def test_refused_purge_keeps_existing_protections(tmp_path, runtime, monkeypatch, problem, reason):
    sid = str(uuid4())
    node = runtime(tmp_path, author="user:remote")
    node.facade.create_space(f"group-{sid}" if problem == "organization" else "leftover", space_id=sid)
    if problem.startswith("bound-acl"):
        directory = str(uuid4())
        node.facade.create_space(f"group-{directory}", space_id=directory)
        node.facade.update_space_meta(directory, {"aclSpaceId": sid})
    node.close()
    path = space_path(tmp_path, sid)
    layout = path / "space.json"
    original = layout.read_bytes()
    if problem == "mismatched-uuid":
        layout.write_bytes(original.replace(sid.encode(), str(uuid4()).encode()))
    else:
        layout.unlink()
    if problem == "bound-acl-refused-directory":
        (space_path(tmp_path, directory) / "space.json").unlink()
    if problem.startswith("bound-acl"):
        (path / "meta.delta").unlink()
    node = runtime(tmp_path)
    assert node.facade.has_refused_space(sid)
    if problem == "repaired":
        layout.write_bytes(original)
    target = path
    if problem == "symlink":
        target = tmp_path / "untouched"
        path.rename(target)
        link_directory(target, path)
    before = snapshot(target)
    read_bytes = Path.read_bytes

    def deny_read(file):
        if file == path / "meta.delta":
            raise OSError(errno.EIO, "injected catalog I/O error")
        return read_bytes(file)

    with monkeypatch.context() as fault:
        if problem == "io":
            fault.setattr(Path, "read_bytes", deny_read)
        with pytest.raises(OrgFsError) as refused:
            node.purge_space(sid)
    assert refused.value.details["reason"] == reason
    assert snapshot(target) == before
    assert not node._intent_path(sid).exists()


def test_refused_purge_fences_the_directory_it_checked(tmp_path, runtime, monkeypatch):
    node = runtime(tmp_path / "target", author="user:remote")
    sid = node.facade.create_space("foreign catalog").space_id
    node.close()
    path = space_path(tmp_path / "target", sid)
    (path / "meta.delta").unlink()
    replacement = runtime(tmp_path / "replacement")
    replacement.facade.create_space("replacement", space_id=sid)
    replacement.close()
    replacement_path = space_path(tmp_path / "replacement", sid)
    before = snapshot(replacement_path)
    node = runtime(tmp_path / "target")
    write_intent = node._write_space_purge_intent

    def swap(space_id, state, *args):
        write_intent(space_id, state, *args)
        if state == "prepared":
            path.rename(tmp_path / "retained")
            replacement_path.rename(path)

    with monkeypatch.context() as fault:
        fault.setattr(node, "_write_space_purge_intent", swap)
        with pytest.raises(OrgFsError, match="unsafe-space-path"):
            node.purge_space(sid)
    assert snapshot(path) == before
    with pytest.raises(OrgFsError, match="space-purge-refused"):
        node.purge_space(sid)
    assert snapshot(path) == before


@pytest.mark.parametrize("restart", [False, True])
def test_explicit_refused_purge_resumes_an_interrupted_intent(tmp_path, runtime, monkeypatch, restart):
    node = runtime(tmp_path, author="user:remote")
    sid = node.facade.create_space("foreign catalog").space_id
    node.close()
    path = space_path(tmp_path, sid)
    (path / "meta.delta").unlink()
    node = runtime(tmp_path)

    def stop(*args):
        raise OSError("interrupted after detaching")

    with monkeypatch.context() as fault:
        fault.setattr(node, "_retire_space_directory", stop)
        with pytest.raises(OrgFsError, match="space-purge-incomplete"):
            node.purge_space(sid)
    assert node._read_space_purge_intent(sid).refused_reason == "owner-metadata-missing"
    assert path.exists()
    if restart:
        node.close()
        node = runtime(tmp_path)
    else:
        assert node.purge_space(sid)["purged"]
    assert not path.exists() and not node._intent_path(sid).exists()
    assert node.facade.create_space("recreated", space_id=sid).space_id == sid
