"""Config rebind uses account privacy, without rewriting caller-owned paths."""

import errno
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.agent.config_rebind import service, tree
from mobe.kernel import harden_private_path, ipc_errors, private_metadata_violation


class _Metadata:
    def __init__(self, actual, **overrides):
        self._actual = actual
        self.__dict__.update(overrides)

    def __getattr__(self, name):
        return getattr(self._actual, name)


def _staging(root: Path) -> Path:
    root.mkdir(mode=0o700)
    harden_private_path(root, mode=0o700)
    root.joinpath("native").mkdir(mode=0o700)
    harden_private_path(root / "native", mode=0o700)
    leaf = root / "native" / "pi"
    leaf.mkdir(mode=0o700)
    harden_private_path(leaf, mode=0o700)
    item = leaf / "AGENTS.md"
    item.write_bytes(b"Review changes before publishing.\n")
    harden_private_path(item, mode=0o600)
    return item


def test_staging_and_existing_managed_roots_use_account_privacy(tmp_path, monkeypatch):
    source = tmp_path / "staging"
    item = _staging(source)
    receipt = tmp_path / "receipts"
    revision = tmp_path / "revisions"
    for path in (receipt, revision):
        path.mkdir(mode=0o700)
        harden_private_path(path, mode=0o700)
    paths = {source, item.parent.parent, item.parent, item, receipt, revision}
    real_lstat = Path.lstat
    seen = {}

    def synthetic_host_stat(path):
        actual = real_lstat(path)
        if path not in paths:
            return actual
        raw_mode = 0o777 if stat.S_ISDIR(actual.st_mode) else 0o666
        return _Metadata(actual, st_mode=stat.S_IFMT(actual.st_mode) | raw_mode)

    def inspect(path, metadata, *, mode):
        assert path in paths
        assert stat.S_IMODE(metadata.st_mode) == (0o777 if path != item else 0o666)
        seen[path] = mode
        return private_metadata_violation(path, real_lstat(path), mode=mode)

    def no_hardening(path, *, mode):
        pytest.fail(f"attempted to harden an existing path: {path}, {mode:o}")

    monkeypatch.setattr(Path, "lstat", synthetic_host_stat)
    monkeypatch.setattr(tree, "private_metadata_violation", inspect, raising=False)
    monkeypatch.setattr(service, "private_metadata_violation", inspect, raising=False)
    monkeypatch.setattr(service, "harden_private_path", no_hardening)
    monkeypatch.setattr(tree, "harden_private_path", no_hardening)

    assert tree.validate_private_tree(source)["harnesses"] == ["pi"]
    service._validate_receipt_root(receipt, create=True)
    assert service._validate_revision_parent(revision, create=True) is False
    assert seen == {path: 0o600 if path == item else 0o700 for path in paths}


@pytest.mark.parametrize(
    ("violation", "code"),
    [
        ("wrong-owner", ipc_errors.AGENT_CONFIG_REBIND_OWNERSHIP),
        ("unsafe-mode", ipc_errors.AGENT_CONFIG_REBIND_MODE),
        ("unsafe-acl", ipc_errors.AGENT_CONFIG_REBIND_MODE),
    ],
)
def test_staging_maps_kernel_privacy_failures_to_existing_codes(tmp_path, monkeypatch, violation, code):
    source = tmp_path / "staging"
    item = _staging(source)

    def inspect(path, metadata, *, mode):
        if path == item:
            return violation
        return private_metadata_violation(path, metadata, mode=mode)

    monkeypatch.setattr(tree, "private_metadata_violation", inspect, raising=False)

    with pytest.raises(tree.ConfigRebindError) as failure:
        tree.validate_private_tree(source)
    assert failure.value.code == code


@pytest.mark.parametrize("entry", ["root", "directory", "file"])
def test_reparse_entries_are_never_snapshotted_or_copied(tmp_path, monkeypatch, entry):
    source = tmp_path / "staging"
    item = _staging(source)
    reparse = {"root": source, "directory": item.parent, "file": item}[entry]
    real_lstat = Path.lstat
    real_iterdir = Path.iterdir

    def with_reparse(path):
        actual = real_lstat(path)
        if path == reparse:
            return _Metadata(actual, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return actual

    def reject_reparse_iteration(path):
        assert path != reparse
        return real_iterdir(path)

    monkeypatch.setattr(Path, "lstat", with_reparse)
    monkeypatch.setattr(Path, "iterdir", reject_reparse_iteration)

    with pytest.raises(tree.ConfigRebindError) as staged:
        tree.validate_private_tree(source)
    expected = (
        ipc_errors.AGENT_CONFIG_REBIND_INVALID_SOURCE
        if entry == "root"
        else ipc_errors.AGENT_CONFIG_REBIND_SYMLINK
    )
    assert staged.value.code == expected
    with pytest.raises(tree.ConfigRebindError) as snapshot:
        tree.tree_snapshot(source)
    assert snapshot.value.code == ipc_errors.AGENT_CONFIG_REBIND_SYMLINK
    with pytest.raises(tree.ConfigRebindError) as copy:
        tree.copy_tree_exact(source, tmp_path / "copy")
    assert copy.value.code == ipc_errors.AGENT_CONFIG_REBIND_SYMLINK


def test_tree_copy_syncs_a_writable_descriptor_before_directory_entries(tmp_path, monkeypatch):
    source = tmp_path / "staging"
    item = _staging(source)
    item.chmod(0o400)
    expected = tree.tree_snapshot(source)
    target = tmp_path / "copy"
    copied = target / item.relative_to(source)
    real_open = Path.open
    real_fsync_directory = tree.fsync_directory
    events = []

    def open_copy(path, *args, **kwargs):
        stream = real_open(path, *args, **kwargs)
        if path == copied and not stream.writable():
            stream.close()
            raise OSError("copy sync requires a writable descriptor")
        return stream

    def sync_file(descriptor):
        os.fsync(descriptor)
        events.append(copied)

    def sync_directory(path):
        real_fsync_directory(path)
        events.append(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", open_copy)
        patch.setattr(tree, "os", SimpleNamespace(**(vars(os) | {"fsync": sync_file})))
        patch.setattr(tree, "fsync_directory", sync_directory)
        tree.copy_tree_exact(source, target)

    assert events == [copied, copied.parent, copied.parent.parent, target]
    assert tree.tree_snapshot(target) == expected
    assert tree.tree_snapshot(source) == expected


@pytest.mark.parametrize("entry", ["hardlink", "symlink", "reparse", "foreign-owner", "writable"])
def test_cleanup_refuses_to_chmod_unsafe_entries(tmp_path, monkeypatch, entry):
    original = _staging(tmp_path / "original")
    original.chmod(stat.S_IREAD)
    mode = original.stat().st_mode
    retired = tmp_path / "retired-target"
    retired.mkdir(mode=0o700)
    harden_private_path(retired, mode=0o700)
    candidate = retired / "copy.md"
    if entry == "hardlink":
        os.link(original, candidate)
    elif entry == "symlink":
        candidate.symlink_to(original)
    else:
        candidate.write_bytes(b"test file")
        harden_private_path(candidate, mode=0o600)
        if entry != "writable":
            candidate.chmod(stat.S_IREAD)
    candidate_mode = candidate.lstat().st_mode
    lstat = Path.lstat
    chmod = Path.chmod

    def metadata(path):
        info = lstat(path)
        if path != candidate or entry == "writable":
            return info
        attributes = stat.FILE_ATTRIBUTE_READONLY
        if entry == "reparse":
            attributes |= stat.FILE_ATTRIBUTE_REPARSE_POINT
        return _Metadata(info, st_file_attributes=attributes)

    def inspect(path, info, *, mode):
        if path == candidate and entry == "foreign-owner":
            return "wrong-owner"
        return private_metadata_violation(path, info, mode=mode)

    def forbid_chmod(path, *args, **kwargs):
        assert path not in {candidate, original}
        chmod(path, *args, **kwargs)

    unlink = os.unlink

    def deny_unlink(path, *, dir_fd=None):
        if Path(path).name == candidate.name:
            raise PermissionError(errno.EACCES, "delete denied", str(path))
        if dir_fd is None:
            unlink(path)
        else:
            unlink(path, dir_fd=dir_fd)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "unlink", deny_unlink)
            patch.setattr(Path, "lstat", metadata)
            patch.setattr(Path, "chmod", forbid_chmod)
            patch.setattr(tree, "private_metadata_violation", inspect)
            with pytest.raises(tree.ConfigRebindError) as refused:
                tree.remove_tree(retired)
        assert refused.value.code == ipc_errors.AGENT_CONFIG_REBIND_CLEANUP_FAILED
        assert original.stat().st_mode == mode
        assert original.read_bytes() == b"Review changes before publishing.\n"
        assert candidate.lstat().st_mode == candidate_mode
    finally:
        original.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_cleanup_rejects_a_readonly_path_outside_the_managed_root(tmp_path, monkeypatch):
    original = _staging(tmp_path / "original")
    original.chmod(stat.S_IREAD)
    retired = tmp_path / "retired-target"
    retired.mkdir(mode=0o700)
    harden_private_path(retired, mode=0o700)
    mode = original.stat().st_mode
    escaped = retired / ".." / original.relative_to(tmp_path)
    lstat = Path.lstat

    def metadata(path):
        info = lstat(path)
        if path == escaped:
            return _Metadata(info, st_file_attributes=stat.FILE_ATTRIBUTE_READONLY)
        return info

    def rmtree(_root, *, onexc):
        onexc(os.unlink, str(escaped), PermissionError(errno.EACCES, "delete denied"))

    try:
        monkeypatch.setattr(Path, "lstat", metadata)
        monkeypatch.setattr(tree, "shutil", SimpleNamespace(rmtree=rmtree))
        with pytest.raises(tree.ConfigRebindError) as refused:
            tree.remove_tree(retired)
        assert refused.value.code == ipc_errors.AGENT_CONFIG_REBIND_CLEANUP_FAILED
        assert original.stat().st_mode == mode
    finally:
        original.chmod(stat.S_IREAD | stat.S_IWRITE)
