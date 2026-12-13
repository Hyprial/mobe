"""Exercise offline DMG legal-subset staging through the real shell stage.

Decision record (2026-12-11): release-gaps generates packaging/legal/dmg on a
networked development machine. Packaging consumes only that directory offline,
replaces stale destination notices, rejects empty or symlinked input, and
copies two Rust lockfile notice sets plus the static page byte-for-byte. Tests
use temporary fixtures and never generate or edit the repository legal tree.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.shell.packaging.desktop_bootstrap.support import (
    LEGAL_FILES,
    forbidden_tool_calls,
    make_thin_repo,
    run_packaging_stage,
)


def _relative_files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_stage_copies_only_the_dmg_legal_subset_offline_and_byte_for_byte(tmp_path: Path) -> None:
    repo = make_thin_repo(tmp_path)
    destination = repo / "clients" / "native" / "src-tauri" / "licenses"
    destination.mkdir(parents=True)
    (destination / "python-runtime.NOTICES.txt").write_text("stale\n", encoding="utf-8")

    result = run_packaging_stage(repo, "stage_licenses")

    assert result.returncode == 0, result.stdout + result.stderr
    assert forbidden_tool_calls(repo) == []
    assert _relative_files(destination) == LEGAL_FILES
    assert all(not path.is_symlink() for path in destination.rglob("*"))
    assert not any("python" in name.lower() or "go-runtime" in name.lower() for name in _relative_files(destination))


@pytest.mark.parametrize("shape", ["missing", "empty", "file-symlink", "directory-symlink"])
def test_stage_rejects_missing_empty_or_symlinked_legal_input(tmp_path: Path, shape: str) -> None:
    repo = make_thin_repo(tmp_path)
    legal = repo / "packaging" / "legal" / "dmg"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside.txt").write_text("outside\n", encoding="utf-8")

    if shape == "missing":
        shutil.rmtree(legal)
    elif shape == "empty":
        shutil.rmtree(legal)
        legal.mkdir()
    elif shape == "file-symlink":
        target = legal / next(iter(LEGAL_FILES))
        target.unlink()
        target.symlink_to(outside / "outside.txt")
    else:
        shutil.rmtree(legal)
        legal.symlink_to(outside, target_is_directory=True)

    result = run_packaging_stage(repo, "stage_licenses")

    assert result.returncode != 0, result.stdout + result.stderr
    assert not (repo / "clients" / "native" / "src-tauri" / "licenses").exists()
