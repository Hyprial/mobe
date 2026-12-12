# Decisions:
# - Keep wheel-building and tree-snapshot helpers in a package-private sibling
#   module so tests import them via relative imports without colliding with
#   other conftest.py modules during full-suite pytest collection.
"""Shared synthetic wheel builders and filesystem helpers for offline_wheels tests."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import os
import stat
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
OFFLINE_SEED_DIR = REPO_ROOT / "packaging" / "clients" / "offline_seed"


def sha256_b64(data: bytes) -> str:
    """Return PEP 427 urlsafe base64 SHA-256 without padding."""

    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def sha256_hex(path: Path) -> str:
    """Return lowercase hexadecimal SHA-256 of a file."""

    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_record(entries: list[tuple[str, bytes]], record_path: str) -> bytes:
    """Render a valid PEP 427 RECORD CSV for the given file entries."""

    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    for relpath, data in entries:
        writer.writerow([relpath, f"sha256={sha256_b64(data)}", str(len(data))])
    writer.writerow([record_path, "", ""])
    return buf.getvalue().encode("utf-8")


def default_metadata(
    name: str,
    version: str,
    requires_dist: list[str] | None = None,
) -> bytes:
    """Render minimal valid Core Metadata 2.1 headers."""

    lines = [
        "Metadata-Version: 2.1",
        f"Name: {name}",
        f"Version: {version}",
    ]
    for req in requires_dist or []:
        lines.append(f"Requires-Dist: {req}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def default_wheel_metadata(
    tags: list[str],
    purelib: bool = True,
    build: str | None = None,
    wheel_version: str = "1.0",
) -> bytes:
    """Render minimal valid PEP 427 WHEEL metadata."""

    lines = [
        f"Wheel-Version: {wheel_version}",
        "Generator: test-harness",
        f"Root-Is-Purelib: {'true' if purelib else 'false'}",
    ]
    for tag in tags:
        lines.append(f"Tag: {tag}")
    if build is not None:
        lines.append(f"Build: {build}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def build_wheel_zip(
    path: Path,
    *,
    dist: str = "sample_pkg",
    version: str = "1.0.0",
    dist_info_dir: str | None = None,
    tags: list[str] | None = None,
    purelib: bool = True,
    build: str | None = None,
    files: dict[str, bytes] | None = None,
    exec_files: set[str] | None = None,
    metadata_bytes: bytes | None = None,
    wheel_bytes: bytes | None = None,
    record_bytes: bytes | None = None,
    include_record: bool = True,
    include_metadata: bool = True,
    include_wheel: bool = True,
    raw_entries: list[tuple[zipfile.ZipInfo, bytes]] | None = None,
    compress_type: int = zipfile.ZIP_DEFLATED,
    meta_name: str | None = None,
    requires_dist: list[str] | None = None,
) -> Path:
    """Write a wheel zip archive at path with optional fault injection."""

    resolved_dist_info = dist_info_dir or f"{dist}-{version}.dist-info"
    resolved_tags = tags if tags is not None else ["py3-none-any"]
    resolved_files = dict(
        files if files is not None else {f"{dist}/__init__.py": b"VALUE = 1\n"}
    )
    resolved_exec = set(exec_files or set())

    all_entries: list[tuple[str, bytes]] = []
    for relpath, data in resolved_files.items():
        all_entries.append((relpath, data))
    if include_metadata:
        meta_content = (
            metadata_bytes
            if metadata_bytes is not None
            else default_metadata(meta_name or dist.replace("_", "-"), version, requires_dist)
        )
        all_entries.append((f"{resolved_dist_info}/METADATA", meta_content))
    if include_wheel:
        wheel_content = (
            wheel_bytes
            if wheel_bytes is not None
            else default_wheel_metadata(resolved_tags, purelib=purelib, build=build)
        )
        all_entries.append((f"{resolved_dist_info}/WHEEL", wheel_content))

    record_path = f"{resolved_dist_info}/RECORD"
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=compress_type) as archive:
        for relpath, data in all_entries:
            info = zipfile.ZipInfo(filename=relpath, date_time=(2026, 1, 2, 3, 4, 5))
            info.compress_type = compress_type
            info.create_system = 3
            mode = 0o755 if relpath in resolved_exec else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, data)
        if include_record:
            rec_content = (
                record_bytes
                if record_bytes is not None
                else make_record(all_entries, record_path)
            )
            info = zipfile.ZipInfo(filename=record_path, date_time=(2026, 1, 2, 3, 4, 5))
            info.compress_type = compress_type
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, rec_content)
        for raw_info, raw_data in raw_entries or []:
            archive.writestr(raw_info, raw_data)
    return path


def snapshot_tree(root: Path) -> list[tuple[str, str, int, int, str | None]]:
    """Capture a full snapshot of every entry under root without following links."""

    rows: list[tuple[str, str, int, int, str | None]] = []

    def visit(directory: Path) -> None:
        for name in sorted(os.listdir(directory)):
            child = directory / name
            rel = child.relative_to(root).as_posix()
            st = os.lstat(child)
            if stat.S_ISDIR(st.st_mode):
                rows.append((rel, "dir", stat.S_IMODE(st.st_mode), st.st_mtime_ns, None))
                visit(child)
            elif stat.S_ISREG(st.st_mode):
                digest = hashlib.sha256(child.read_bytes()).hexdigest()
                rows.append((rel, "file", stat.S_IMODE(st.st_mode), st.st_mtime_ns, digest))
            else:
                rows.append((rel, "other", stat.S_IMODE(st.st_mode), st.st_mtime_ns, None))

    visit(root)
    return rows


def set_tree_readonly(root: Path, readonly: bool) -> None:
    """Toggle read-only permissions on a tree on POSIX platforms."""

    if os.name != "posix":
        return
    dirs: list[Path] = []
    files: list[Path] = []
    for current, _sub, names in os.walk(root, followlinks=False):
        current_path = Path(current)
        dirs.append(current_path)
        for name in names:
            files.append(current_path / name)
    if readonly:
        for file_path in files:
            mode = stat.S_IMODE(os.lstat(file_path).st_mode)
            os.chmod(file_path, mode & ~0o222)
        for dir_path in reversed(dirs):
            os.chmod(dir_path, 0o555)
    else:
        for dir_path in dirs:
            os.chmod(dir_path, 0o755)
        for file_path in files:
            mode = stat.S_IMODE(os.lstat(file_path).st_mode)
            os.chmod(file_path, mode | 0o200)
