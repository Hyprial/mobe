"""Regression tests for #2413 staging folder placement and leftover cleanup."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import mobe.core.app.updates as updates


def _uv_env(root: Path, tools: Path) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(root),
        "USERPROFILE": str(root),
        "UV_TOOL_DIR": str(tools),
        "UV_TOOL_BIN_DIR": str(root / "bin"),
        "UV_CACHE_DIR": str(root / "cache"),
        "UV_OFFLINE": "1",
        "UV_NO_CONFIG": "1",
        "UV_PYTHON_DOWNLOADS": "never",
    }
    for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def test_legacy_unmarked_previous_scripts_python_exe_is_pruned(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    leftover = tools / ".mobe-upgrade-legacy01"
    python_exe = leftover / "previous" / "Scripts" / "python.exe"
    python_exe.parent.mkdir(parents=True)
    python_exe.write_bytes(b"MZ-stub")

    assert updates.staging.prune_staging(tools) == 0
    assert not leftover.exists()


def test_legacy_unmarked_partial_delete_remains_recognizable_across_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = tmp_path / "tools"
    leftover_exe = tools / ".mobe-upgrade-partial-exe"
    (leftover_exe / "previous" / "Scripts").mkdir(parents=True)
    (leftover_exe / "previous" / "Lib" / "site-packages" / "mobe").mkdir(parents=True)
    busy_exe = leftover_exe / "previous" / "Scripts" / "python.exe"
    busy_exe.write_bytes(b"MZ-busy")
    (leftover_exe / "previous" / "Scripts" / "mobe.exe").write_bytes(b"MZ-free")
    (leftover_exe / "previous" / "Lib" / "site-packages" / "mobe" / "__init__.py").write_text("", encoding="utf-8")
    (leftover_exe / "previous" / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")

    leftover_pyd = tools / ".mobe-upgrade-partial-pyd"
    (leftover_pyd / "previous" / "Scripts").mkdir(parents=True)
    (leftover_pyd / "previous" / "Lib" / "site-packages" / "mobe").mkdir(parents=True)
    (leftover_pyd / "previous" / "Scripts" / "mobe.exe").write_bytes(b"MZ-free")
    busy_pyd = leftover_pyd / "previous" / "Lib" / "site-packages" / "mobe" / "_core.pyd"
    busy_pyd.write_bytes(b"MZ-pyd")

    leftover_empty_prev = tools / ".mobe-upgrade-partial-rmdir"
    empty_prev = leftover_empty_prev / "previous"
    (empty_prev / "Scripts").mkdir(parents=True)
    (empty_prev / "Scripts" / "mobe.exe").write_bytes(b"MZ-free")

    locked = True
    real_unlink = os.unlink
    real_rmdir = os.rmdir

    def guarded_unlink(path: os.PathLike[str] | str, *args: object, **kwargs: object) -> None:
        if locked and Path(path) in {busy_exe, busy_pyd}:
            raise PermissionError("file in use by old process")
        real_unlink(path, *args, **kwargs)

    def guarded_rmdir(path: os.PathLike[str] | str, *args: object, **kwargs: object) -> None:
        if locked and Path(path) == empty_prev:
            raise PermissionError("directory handle busy")
        real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", guarded_unlink)
    monkeypatch.setattr(os, "rmdir", guarded_rmdir)

    assert updates.staging.prune_staging(tools) == 3
    assert busy_exe.is_file()
    assert not (leftover_exe / "previous" / "Lib").exists()
    assert not (leftover_exe / "previous" / "pyvenv.cfg").exists()
    assert busy_pyd.is_file()
    assert not (leftover_pyd / "previous" / "Scripts").exists()
    assert empty_prev.is_dir()
    assert list(empty_prev.iterdir()) == []

    locked = False
    assert updates.staging.prune_staging(tools) == 0
    assert not leftover_exe.exists()
    assert not leftover_pyd.exists()
    assert not leftover_empty_prev.exists()


def test_busy_owned_stage_keeps_markers_then_prunes_after_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    staging = updates.staging
    tools = tmp_path / "tools"
    tools.mkdir()
    locked = True
    locked_target: Path | None = None
    real_unlink = os.unlink

    def guarded_unlink(path: os.PathLike[str] | str, *args: object, **kwargs: object) -> None:
        if locked and locked_target is not None and Path(path) == locked_target:
            raise PermissionError("python.exe locked")
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", guarded_unlink)

    with caplog.at_level("WARNING", logger=staging.__name__):
        with staging.staging_directory(tools) as stage:
            locked_target = stage / "previous" / "Scripts" / "python.exe"
            locked_target.parent.mkdir(parents=True)
            locked_target.write_bytes(b"MZ-running")
            (stage / "extra.whl").write_bytes(b"wheel")

    assert stage.is_dir()
    assert any(stage.name in rec.message for rec in caplog.records)
    assert locked_target is not None and locked_target.is_file()
    assert not (stage / "extra.whl").exists()
    assert (stage / ".mobe-stage-owned").is_file()
    assert (stage / ".mobe-stage.lock").is_file()

    assert staging.prune_staging(tools) == 1
    assert stage.is_dir()
    assert (stage / ".mobe-stage-owned").is_file()
    assert (stage / ".mobe-stage.lock").is_file()

    locked = False
    assert staging.prune_staging(tools) == 0
    assert not stage.exists()


def test_legacy_unmarked_unrecognized_and_protected_dirs_stay_untouched(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()

    empty_dir = tools / ".mobe-upgrade-empty"
    empty_dir.mkdir()

    random_top = tools / ".mobe-upgrade-random"
    random_top.mkdir()
    (random_top / "notes.txt").write_text("keep", encoding="utf-8")

    mixed = tools / ".mobe-upgrade-mixed"
    (mixed / "previous" / "Scripts").mkdir(parents=True)
    (mixed / "previous" / "Scripts" / "python.exe").write_bytes(b"exe")
    (mixed / "unexpected.txt").write_text("keep", encoding="utf-8")

    unknown_child = tools / ".mobe-upgrade-unknown"
    (unknown_child / "previous").mkdir(parents=True)
    (unknown_child / "previous" / "user-data.txt").write_text("keep", encoding="utf-8")

    preserved = tools / ".mobe-upgrade-preserved"
    (preserved / "previous" / "Scripts").mkdir(parents=True)
    (preserved / "previous" / "Scripts" / "python.exe").write_bytes(b"exe")
    (preserved / ".preserve").touch()

    installing = tools / ".mobe-upgrade-installing"
    (installing / "previous" / "Scripts").mkdir(parents=True)
    (installing / "previous" / "Scripts" / "python.exe").write_bytes(b"exe")
    (installing / ".mobe-stage-installing").touch()

    assert updates.staging.prune_staging(tools) == 0

    assert empty_dir.is_dir()
    assert (random_top / "notes.txt").is_file()
    assert (mixed / "previous" / "Scripts" / "python.exe").is_file()
    assert (unknown_child / "previous" / "user-data.txt").is_file()
    assert (preserved / "previous" / "Scripts" / "python.exe").is_file()
    assert (installing / "previous" / "Scripts" / "python.exe").is_file()


def test_cleanup_never_follows_reparse_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    reparse_dir = tools / ".mobe-upgrade-reparse"
    reparse_leaf = reparse_dir / "previous" / "Scripts" / "junction"
    reparse_leaf.mkdir(parents=True)
    (reparse_leaf / "python.exe").write_bytes(b"exe")
    reparse_ino = reparse_leaf.lstat().st_ino
    real_is_reparse = updates.staging.path_is_reparse

    monkeypatch.setattr(
        updates.staging,
        "path_is_reparse",
        lambda info: info.st_ino == reparse_ino or real_is_reparse(info),
    )

    assert updates.staging.prune_staging(tools) == 0
    assert (reparse_leaf / "python.exe").is_file()


def test_cleanup_never_follows_symlinks(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    outside = tmp_path / "outside"
    (outside / "Scripts").mkdir(parents=True)
    secret = outside / "Scripts" / "secret.txt"
    secret.write_text("do-not-delete", encoding="utf-8")

    link_prev = tools / ".mobe-upgrade-link-prev"
    link_prev.mkdir()
    try:
        (link_prev / "previous").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")

    link_inner = tools / ".mobe-upgrade-link-inner"
    (link_inner / "previous" / "Scripts").mkdir(parents=True)
    (link_inner / "previous" / "Scripts" / "escape").symlink_to(outside, target_is_directory=True)

    assert updates.staging.prune_staging(tools) == 0
    assert secret.is_file()
    assert (link_prev / "previous").is_symlink()
    assert (link_inner / "previous" / "Scripts" / "escape").is_symlink()

    with updates.staging.staging_directory(tools) as owned_stage:
        (owned_stage / "escape").symlink_to(outside, target_is_directory=True)
    assert not owned_stage.exists()
    assert secret.is_file()


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not available")
def test_real_uv_tool_list_exits_zero_with_active_or_leftover_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staging = updates.staging
    root = tmp_path / "uv-root"
    tools = root / "tools"
    tools.mkdir(parents=True)
    env = _uv_env(root, tools)

    with staging.staging_directory(tools) as stage:
        assert stage.parent == root
        assert len(stage.name) <= 18
        assert list(tools.iterdir()) == []
        listed = subprocess.run(["uv", "tool", "list"], env=env, text=True, capture_output=True, timeout=15)
        assert listed.returncode == 0
        assert "warning" not in listed.stderr.lower()
        assert "error" not in listed.stderr.lower()
        uninstalled = subprocess.run(["uv", "tool", "uninstall", "--all"], env=env, text=True, capture_output=True, timeout=15)
        assert uninstalled.returncode == 0
        assert stage.is_dir()

    tools.mkdir(exist_ok=True)
    monkeypatch.setattr(staging, "_can_use_sibling_parent", lambda _root: False)
    with staging.staging_directory(tools) as fallback_stage:
        assert fallback_stage.parent == tools
        listed_fb = subprocess.run(["uv", "tool", "list"], env=env, text=True, capture_output=True, timeout=15)
        assert listed_fb.returncode == 0
    assert not fallback_stage.exists()


def test_prune_current_installation_staging_uses_mobe_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = tmp_path / "tools"
    prefix = tools / "mobe"
    prefix.mkdir(parents=True)
    leftover = tools / ".mobe-upgrade-from-old"
    (leftover / "previous" / "Scripts").mkdir(parents=True)
    (leftover / "previous" / "Scripts" / "python.exe").write_bytes(b"exe")

    monkeypatch.setattr(sys, "prefix", str(prefix))
    assert updates.staging.prune_current_installation_staging() == 0
    assert not leftover.exists()
