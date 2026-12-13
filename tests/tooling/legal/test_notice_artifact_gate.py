"""The artifact gate reads the shipped bytes, not the repository's good intentions.

A wheel must carry ``packaging/legal/wheel`` inside its ``*.dist-info/licenses``
directory; a desktop staging ``licenses/`` directory must equal
``packaging/legal/dmg`` byte for byte, in both directions.  These tests build
tiny wheels and staging directories locally; no release workflow is involved.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import zipfile

import verify_third_party_notices as gate


def build_wheel(tmp_path: Path, legal_root: Path, *, tamper: bool = False) -> Path:
    wheel = tmp_path / "mobe-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("mobe/__init__.py", "")
        for path in sorted((legal_root / "wheel").rglob("*")):
            if path.is_file():
                relative = path.relative_to(legal_root / "wheel").as_posix()
                data = path.read_bytes()
                if tamper and relative.endswith("LICENSE"):
                    data = b"tampered\n"
                archive.writestr(f"mobe-0.1.0.dist-info/licenses/{relative}", data)
    return wheel


def test_wheel_with_matching_licenses_passes(tmp_path: Path, legal_root: Path) -> None:
    wheel = build_wheel(tmp_path, legal_root)
    assert gate.verify_wheel(wheel, legal_root) == []


def test_wheel_without_licenses_is_red(tmp_path: Path, legal_root: Path) -> None:
    wheel = tmp_path / "mobe-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("mobe/__init__.py", "")
    errors = gate.verify_wheel(wheel, legal_root)
    assert any("licenses" in error for error in errors)


def test_wheel_with_tampered_notice_is_red(tmp_path: Path, legal_root: Path) -> None:
    wheel = build_wheel(tmp_path, legal_root, tamper=True)
    assert gate.verify_wheel(wheel, legal_root) != []


def test_staging_dir_must_equal_the_dmg_tree(tmp_path: Path, legal_root: Path) -> None:
    staging = tmp_path / "staging/licenses"
    shutil.copytree(legal_root / "dmg", staging)
    assert gate.verify_staging(staging, legal_root, "dmg") == []
    (staging / "third-party/cargo/tauri/LICENSE").unlink()
    assert gate.verify_staging(staging, legal_root, "dmg") != []


def test_staging_dir_rejects_extra_files(tmp_path: Path, legal_root: Path) -> None:
    staging = tmp_path / "staging/licenses"
    shutil.copytree(legal_root / "dmg", staging)
    (staging / "unexpected.txt").write_text("extra\n")
    assert gate.verify_staging(staging, legal_root, "dmg") != []
