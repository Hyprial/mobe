"""Synthetic fixtures for the bound member's read-only harness layout."""

import builtins
from dataclasses import replace
from hashlib import sha256
from importlib import import_module
from itertools import product
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest


_MODULE = "mobe.core.runtime.agent.home.harness_layout"


def _layout_module():
    try:
        return import_module(_MODULE)
    except ModuleNotFoundError as error:
        if error.name != _MODULE:
            raise
    pytest.fail("B1a candidate path calculation and directory observation are absent", pytrace=False)


@pytest.fixture
def home(tmp_path):
    agent_home = tmp_path.resolve(strict=True) / "agent-home"
    agent_home.mkdir()
    return agent_home


@pytest.fixture
def observed_layout(home):
    module = _layout_module()
    if not (
        os.open in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
        and os.scandir in os.supports_fd
        and getattr(os, "O_DIRECTORY", 0)
        and getattr(os, "O_NOFOLLOW", 0)
    ):
        pytest.skip("requires descriptor-relative no-follow directory observation")
    return module, _candidates(module, home)


def _candidates(module, home, *, name="atlas", member=None, harness="codex", model="model-a", binding_ref="binding-a"):
    return module.layout_for(home, name, member, harness, model, binding_ref)


@pytest.mark.parametrize(
    ("member", "model", "binding_ref", "encoded"),
    [
        (None, "model-a", "binding-a", b'["atlas", "codex", "model-a", "binding-a"]'),
        (
            "团队/agent@host", "模型", "绑定",
            rb'["\u56e2\u961f/agent@host", "codex", "\u6a21\u578b", "\u7ed1\u5b9a"]',
        ),
        (
            'owner/"agent"@host', "model-a", "binding-b",
            rb'["owner/\"agent\"@host", "codex", "model-a", "binding-b"]',
        ),
    ],
)
def test_legacy_exact(home, member, model, binding_ref, encoded):
    module = _layout_module()
    layout = _candidates(module, home, member=member, model=model, binding_ref=binding_ref)
    assert layout.legacy == home / "model-launch" / sha256(encoded).hexdigest()
    assert binding_ref not in repr(layout)


def test_current_identity(home):
    module = _layout_module()
    own = _candidates(module, home)
    assert own.current == home / "harness" / sha256(b'["own"]').hexdigest() / "codex"
    for name, member in [("atlas", ""), ("atlas", "atlas"), ("renamed", None), ("renamed", "renamed")]:
        assert _candidates(module, home, name=name, member=member).current == own.current

    member = "owner-one/worker@host"
    original = _candidates(module, home, member=member)
    assert original.current == home / "harness" / sha256(b'["member", "owner-one/worker@host"]').hexdigest() / "codex"
    for changed in (
        _candidates(module, home, member=member, model="model-b"),
        _candidates(module, home, member=member, binding_ref="binding-b"),
    ):
        assert changed.current == original.current
        assert changed.legacy != original.legacy
    assert _candidates(module, home, member="owner-two/worker@host").current != original.current
    assert _candidates(module, home, member=member, harness="pi").current == original.current.with_name("pi")


def _populate(path, state):
    if state != "missing":
        path.mkdir(parents=True)
    if state == "populated":
        (path / "synthetic-record").write_bytes(b"synthetic")


def _snapshot(root):
    entries = {}
    for path in [root, *sorted(root.rglob("*"))]:
        metadata = path.lstat()
        content = sha256(path.read_bytes()).hexdigest() if stat.S_ISREG(metadata.st_mode) else None
        entries[path.relative_to(root)] = (metadata.st_mode, metadata.st_mtime_ns, content)
    return entries


@pytest.mark.parametrize(("current", "legacy"), product(("missing", "empty", "populated"), repeat=2))
def test_observe_matrix(observed_layout, current, legacy):
    module, layout = observed_layout
    _populate(layout.current, current)
    _populate(layout.legacy, legacy)
    _populate(layout.legacy.with_name("other-model"), "populated")
    before = _snapshot(layout.home)

    first = module.inspect_layout(layout)
    second = module.inspect_layout(layout)

    assert (first.current, first.legacy) == (current, legacy)
    assert second == first
    assert _snapshot(layout.home) == before


@pytest.mark.parametrize(
    "harness",
    ["", ".", "..", "/abs", "a/b", "a\\b", "C:pi", "pi:stream", "pi.", "pi ", "NUL.txt", "con .txt", "COM¹", "pi\0"],
)
def test_refuse_unsafe_harness(home, harness):
    with pytest.raises(ValueError, match="harness"):
        _candidates(_layout_module(), home, harness=harness)


def test_current_identity_accepts_com10(home):
    layout = _candidates(_layout_module(), home, harness="COM10")
    assert layout.current == home / "harness" / sha256(b'["own"]').hexdigest() / "COM10"


@pytest.mark.parametrize("binding_ref", [None, ""])
def test_refuse_unsafe_unbound(home, binding_ref):
    with pytest.raises(ValueError, match="binding"):
        _candidates(_layout_module(), home, binding_ref=binding_ref)


def test_refuse_unsafe_home_and_candidates(home):
    module = _layout_module()
    for invalid_home in (Path("relative"), home / ".." / "elsewhere"):
        with pytest.raises(ValueError, match="home"):
            _candidates(module, invalid_home)

    layout = _candidates(module, home)
    for candidate in (home.parent / "outside", home / ".." / "outside", home / "unrelated"):
        with pytest.raises(ValueError, match="candidate"):
            module.inspect_layout(replace(layout, current=candidate))


@pytest.mark.parametrize("position", ["home-parent", "home", "current-parent", "current", "legacy"])
@pytest.mark.parametrize("entry_type", ["symlink", "file"])
def test_refuse_unsafe_path_entry(observed_layout, position, entry_type):
    module, layout = observed_layout
    if position == "home-parent":
        layout = _candidates(module, layout.home / "parent" / "nested-home")
    paths = {
        "home-parent": layout.home.parent,
        "home": layout.home,
        "current-parent": layout.current.parent,
        "current": layout.current,
        "legacy": layout.legacy,
    }
    path = paths[position]
    witness = layout.home.parent.parent / "witness" if position == "home-parent" else layout.home.parent / "witness"
    _populate(witness, "populated")
    before = _snapshot(witness)
    if position == "home":
        path.rmdir()
    path.parent.mkdir(parents=True, exist_ok=True)
    if entry_type == "symlink":
        try:
            path.symlink_to(witness, target_is_directory=True)
        except NotImplementedError:
            pytest.skip("filesystem cannot create directory symlink fixtures")
    else:
        path.write_text("synthetic", encoding="utf-8")

    result = module.inspect_layout(layout)

    expected = ("unsafe", "unsafe")
    if position.startswith("current"):
        expected = ("unsafe", "missing")
    elif position == "legacy":
        expected = ("missing", "unsafe")
    assert (result.current, result.legacy) == expected
    assert _snapshot(witness) == before


def test_refuse_unsafe_reparse_attribute(observed_layout, monkeypatch):
    module, layout = observed_layout
    _populate(layout.current, "empty")
    metadata = module._entry_metadata

    def with_reparse(name, parent):
        if name == layout.current.name:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return metadata(name, parent)

    monkeypatch.setattr(module, "_entry_metadata", with_reparse)
    result = module.inspect_layout(layout)
    assert (result.current, result.legacy) == ("unsafe", "missing")


def test_io_failure_enumeration_denied(observed_layout, monkeypatch):
    module, layout = observed_layout
    _populate(layout.current, "populated")
    enumerate_directory = module._has_entries
    identity = layout.current.stat()

    def denied(directory):
        opened = os.fstat(directory)
        if (opened.st_dev, opened.st_ino) == (identity.st_dev, identity.st_ino):
            raise PermissionError("private filename sentinel")
        return enumerate_directory(directory)

    monkeypatch.setattr(module, "_has_entries", denied)
    result = module.inspect_layout(layout)
    assert (result.current, result.legacy) == ("unknown", "missing")
    assert "private filename sentinel" not in repr(result)


@pytest.mark.parametrize("change", ["remove", "replace"])
def test_io_failure_leaf_changes_during_enumeration(observed_layout, monkeypatch, change):
    module, layout = observed_layout
    _populate(layout.current, "empty")
    _populate(layout.legacy, "populated")
    enumerate_directory = module._has_entries
    changed = False

    def change_after_open(directory):
        nonlocal changed
        if not changed:
            layout.current.rename(layout.current.with_name("original"))
            if change == "replace":
                layout.current.mkdir()
            changed = True
        return enumerate_directory(directory)

    monkeypatch.setattr(module, "_has_entries", change_after_open)
    result = module.inspect_layout(layout)
    assert changed
    assert (result.current, result.legacy) == ("unknown", "populated")


def test_io_failure_link_replaces_parent_before_open(observed_layout, monkeypatch):
    module, layout = observed_layout
    _populate(layout.current, "empty")
    witness = layout.home / "witness"
    _populate(witness / layout.current.name, "populated")
    link = layout.home / "replacement"
    try:
        link.symlink_to(witness, target_is_directory=True)
    except NotImplementedError:
        pytest.skip("filesystem cannot create directory symlink fixtures")
    metadata = module._entry_metadata
    changed = False

    def replace_after_stat(name, parent):
        nonlocal changed
        result = metadata(name, parent)
        if name == layout.current.parent.name and not changed:
            layout.current.parent.rename(layout.home / "original")
            link.rename(layout.current.parent)
            changed = True
        return result

    def must_not_enumerate(directory):
        pytest.fail(f"enumerated descriptor {directory} after a parent became a link")

    monkeypatch.setattr(module, "_entry_metadata", replace_after_stat)
    monkeypatch.setattr(module, "_has_entries", must_not_enumerate)
    result = module.inspect_layout(layout)
    assert changed
    assert (result.current, result.legacy) == ("unknown", "missing")


def test_io_failure_missing_child_appears(observed_layout, monkeypatch):
    module, layout = observed_layout
    layout.current.parent.mkdir(parents=True)
    metadata = module._entry_metadata
    changed = False

    def create_after_missing(name, parent):
        nonlocal changed
        try:
            return metadata(name, parent)
        except FileNotFoundError:
            if name == layout.current.name and not changed:
                layout.current.mkdir()
                changed = True
            raise

    monkeypatch.setattr(module, "_entry_metadata", create_after_missing)
    result = module.inspect_layout(layout)
    assert changed
    assert (result.current, result.legacy) == ("unknown", "missing")


def test_io_failure_without_descriptor_capability(home, monkeypatch):
    module = _layout_module()
    with monkeypatch.context() as patch:
        patch.setattr(os, "supports_dir_fd", set())
        patch.setattr(module, "_entry_metadata", _unexpected_io)
        patch.setattr(module, "_has_entries", _unexpected_io)
        layout = _candidates(module, home)
        result = module.inspect_layout(layout)

    assert layout.current.is_relative_to(home)
    assert (result.current, result.legacy) == ("unknown", "unknown")


def _unexpected_io(*args, **kwargs):
    pytest.fail("unexpected file read or filesystem mutation")


@pytest.mark.parametrize("populate", [False, True])
def test_no_writes(observed_layout, monkeypatch, populate):
    module, layout = observed_layout
    if populate:
        _populate(layout.current, "populated")
        _populate(layout.legacy, "empty")
        other_digest = sha256(b'["atlas", "codex", "other-model", "binding-a"]').hexdigest()
        _populate(layout.legacy.with_name(other_digest), "populated")
    else:
        assert not layout.current.parent.exists()
        assert not layout.legacy.parent.exists()

    directories = [layout.home, *(path for path in layout.home.rglob("*") if path.is_dir())]
    original_modes = {path: stat.S_IMODE(path.stat().st_mode) for path in directories}
    os_open = os.open

    def read_only_directory(path, flags, mode=0o777, **kwargs):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            _unexpected_io()
        if not flags & getattr(os, "O_DIRECTORY", 0) or not flags & getattr(os, "O_NOFOLLOW", 0):
            _unexpected_io()
        return os_open(path, flags, mode, **kwargs)

    changed_modes = {}
    try:
        for path, original_mode in original_modes.items():
            read_only_mode = original_mode & ~0o222
            path.chmod(read_only_mode)
            changed_modes[path] = original_mode
            assert stat.S_IMODE(path.stat().st_mode) == read_only_mode
        if any(os.access(path, os.W_OK) for path in directories):
            pytest.skip("test identity can write the fixture directories despite cleared mode bits")
        before = _snapshot(layout.home)

        with monkeypatch.context() as patch:
            patch.setattr(os, "open", read_only_directory)
            patch.setattr(os, "supports_dir_fd", os.supports_dir_fd | {read_only_directory})
            patch.setattr(builtins, "open", _unexpected_io)
            patch.setattr(Path, "open", _unexpected_io)
            for operation in ("mkdir", "chmod", "rename", "replace", "unlink", "rmdir"):
                patch.setattr(os, operation, _unexpected_io)
            rebuilt = _candidates(module, layout.home)
            result = module.inspect_layout(rebuilt)

        expected = ("populated", "empty") if populate else ("missing", "missing")
        assert rebuilt == layout
        assert (result.current, result.legacy) == expected
        assert _snapshot(layout.home) == before
    finally:
        for path, original_mode in changed_modes.items():
            path.chmod(original_mode)
