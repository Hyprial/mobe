#!/usr/bin/env python3
# Decisions (KP-433 macOS DMG offline seed):
# - Stdlib-only module bundled under Contents/Resources/offline-seed/wheels.py
#   and imported via bare sibling import (`import wheels`) by inventory.py
#   under `python3.12 -I -B -S`, so it has zero third-party or site
#   dependencies.
# - expand_wheel(wheel, destination) validates PEP 427 wheel filename, zip
#   structure, safe relative paths, exact/casefold/Unicode-normalization/prefix
#   collision freedom, regular-file-only membership (no symlinks, special
#   files, encrypted entries, or orphan empty directories), single .dist-info
#   metadata consistency (WHEEL + METADATA), and exact RECORD SHA-256/size
#   digests before atomically moving an extracted tree into absent destination.
#   File modes normalize to 0o755 (any execute bit) or 0o644, directories 0o755.
# - rebuild_wheel(expanded, output) validates the expanded wheel directory
#   without mutating it (supporting read-only mounted bundles), enforces the
#   same path, link, special-file, empty-directory, metadata, and RECORD
#   structural/membership rules, and writes a deterministic ZIP_STORED archive
#   (fixed 1980-01-01 00:00:00 timestamp, create_system=3, normalized 0o755 /
#   0o644 external_attr, UTF-8 byte entry order, regenerated RECORD last with
#   current post-sign SHA-256 digests and byte sizes) atomically to output,
#   returning the lowercase hexadecimal SHA-256 of the rebuilt wheel.
# - Post-sign Mach-O binaries inside expanded wheels change bytes and size
#   after codesign without mutating expanded/.../RECORD; therefore expand_wheel
#   verifies pre-sign RECORD digests against the input archive while
#   rebuild_wheel validates RECORD syntax and exact file membership and
#   regenerates RECORD digests from current files on disk (which inventory.py
#   binds via SHA256SUMS and app code signing).
"""Stdlib-only offline-seed wheel validation, expansion, and deterministic rebuild."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import os
import re
import shutil
import stat
import tempfile
import unicodedata
import zipfile
from dataclasses import dataclass
from email.parser import Parser
from pathlib import Path

FIXED_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
ZIP_CREATE_SYSTEM_UNIX = 3
ZIP_VERSION_20 = 20
ALLOWED_ZIP_COMPRESSIONS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})

_DIST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._]*[A-Za-z0-9])?$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.!+_]*[A-Za-z0-9])?$")
_BUILD_TAG_RE = re.compile(r"^[0-9][A-Za-z0-9_]*$")
_TAG_ATOM_RE = re.compile(r"^[A-Za-z0-9_]+$")
_SHA256_RECORD_RE = re.compile(r"^sha256=[A-Za-z0-9_-]{43}$")
_SIZE_RECORD_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
_WHEEL_VERSION_RE = re.compile(r"^([0-9]+)\.([0-9]+)$")


@dataclass(frozen=True)
class _WheelFilename:
    raw: str
    dist: str
    version: str
    build_tag: str | None
    py_tags: tuple[str, ...]
    abi_tags: tuple[str, ...]
    plat_tags: tuple[str, ...]

    @property
    def expanded_tags(self) -> frozenset[str]:
        return frozenset(
            f"{py}-{abi}-{plat}"
            for py in self.py_tags
            for abi in self.abi_tags
            for plat in self.plat_tags
        )


@dataclass(frozen=True)
class _FileEntry:
    relpath: str
    data: bytes
    sha256_b64: str
    size: int
    is_exec: bool


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name.strip()).lower()


def _normalize_version(version: str) -> str:
    raw = version.strip().lower()
    public, sep, local = raw.partition("+")
    public = re.sub(r"[-_]+", "_", public)
    epoch, epoch_sep, rest = public.partition("!")
    if not epoch_sep:
        epoch, rest = "", public
    else:
        epoch = str(int(epoch)) if epoch.isdigit() else epoch
    normalized_rest = re.sub(r"(?<![0-9])0+([0-9]+)", r"\1", rest)
    rebuilt = f"{epoch}!{normalized_rest}" if epoch_sep else normalized_rest
    if sep:
        return f"{rebuilt}+{re.sub(r'[-_.]+', '.', local)}"
    return rebuilt


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _sha256_urlsafe_b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def _parse_tag_set(raw: str, label: str, filename: str) -> tuple[str, ...]:
    if not raw:
        raise ValueError(f"invalid wheel filename {filename!r}: empty {label} tag")
    parts = tuple(raw.split("."))
    for atom in parts:
        if not _TAG_ATOM_RE.match(atom):
            raise ValueError(f"invalid wheel filename {filename!r}: bad {label} tag {raw!r}")
    return parts


def _parse_wheel_filename(name: str) -> _WheelFilename:
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or _has_control_chars(name):
        raise ValueError(f"invalid wheel filename: {name!r}")
    if not name.endswith(".whl"):
        raise ValueError(f"invalid wheel filename {name!r}: expected .whl suffix")
    stem = name[:-4]
    parts = stem.split("-")
    if len(parts) == 5:
        dist, version, py_raw, abi_raw, plat_raw = parts
        build_tag = None
    elif len(parts) == 6:
        dist, version, build_tag, py_raw, abi_raw, plat_raw = parts
        if not _BUILD_TAG_RE.match(build_tag):
            raise ValueError(f"invalid wheel filename {name!r}: invalid build tag {build_tag!r}")
    else:
        raise ValueError(f"invalid wheel filename {name!r}: expected 5 or 6 dash-separated parts")
    if not _DIST_RE.match(dist):
        raise ValueError(f"invalid wheel filename {name!r}: invalid distribution {dist!r}")
    if not _VERSION_RE.match(version):
        raise ValueError(f"invalid wheel filename {name!r}: invalid version {version!r}")
    py_tags = _parse_tag_set(py_raw, "python", name)
    abi_tags = _parse_tag_set(abi_raw, "abi", name)
    plat_tags = _parse_tag_set(plat_raw, "platform", name)
    return _WheelFilename(
        raw=name,
        dist=dist,
        version=version,
        build_tag=build_tag,
        py_tags=py_tags,
        abi_tags=abi_tags,
        plat_tags=plat_tags,
    )


def _validate_relpath(raw: str, *, allow_dir: bool = False) -> tuple[str, tuple[str, ...]]:
    if not isinstance(raw, str) or not raw:
        raise ValueError("empty relative path in wheel")
    if "\\" in raw or _has_control_chars(raw):
        raise ValueError(f"unsafe relative path in wheel: {raw!r}")
    if raw.startswith("/"):
        raise ValueError(f"absolute path not allowed in wheel: {raw!r}")
    trimmed = raw
    if trimmed.endswith("/"):
        if not allow_dir:
            raise ValueError(f"trailing slash not allowed for file path: {raw!r}")
        trimmed = trimmed[:-1]
        if not trimmed or trimmed.endswith("/"):
            raise ValueError(f"unsafe directory path in wheel: {raw!r}")
    segments = tuple(trimmed.split("/"))
    if any(seg in {"", ".", ".."} for seg in segments):
        raise ValueError(f"unsafe path segment in wheel: {raw!r}")
    if ":" in segments[0]:
        raise ValueError(f"drive or colon prefix not allowed in wheel path: {raw!r}")
    return trimmed, segments


def _collision_key(segment: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", segment).casefold())


class _CollisionTracker:
    """Detect exact, casefold, Unicode-normalization, and file/dir prefix collisions."""

    def __init__(self) -> None:
        self._nodes: dict[tuple[tuple[str, ...], str], tuple[str, str]] = {}

    def register(self, segments: tuple[str, ...], *, is_dir: bool) -> None:
        norm_segments = tuple(_collision_key(seg) for seg in segments)
        last_index = len(segments) - 1
        for idx, seg in enumerate(segments):
            kind = "dir" if (idx < last_index or is_dir) else "file"
            key = (norm_segments[:idx], norm_segments[idx])
            existing = self._nodes.get(key)
            if existing is None:
                self._nodes[key] = (seg, kind)
                continue
            existing_seg, existing_kind = existing
            if existing_kind != kind:
                joined = "/".join(segments)
                raise ValueError(f"path collision between file and directory: {joined!r}")
            if kind == "file":
                joined = "/".join(segments)
                raise ValueError(f"duplicate or casefold collision for file path: {joined!r}")
            if existing_seg != seg:
                joined = "/".join(segments)
                raise ValueError(
                    f"casefold/normalization collision for directory {seg!r} vs {existing_seg!r} in {joined!r}"
                )


def _decode_utf8_strict(data: bytes, label: str) -> str:
    if b"\x00" in data:
        raise ValueError(f"{label} contains NUL bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label} is not valid UTF-8: {exc}") from exc


def _locate_dist_info(files: dict[str, _FileEntry], wheel_info: _WheelFilename) -> str:
    top_dirs = {rel.split("/", 1)[0] for rel in files if "/" in rel}
    dist_info_dirs = sorted(d for d in top_dirs if d.lower().endswith(".dist-info"))
    if len(dist_info_dirs) != 1:
        raise ValueError(f"expected exactly one top-level .dist-info directory, found {dist_info_dirs!r}")
    dist_info = dist_info_dirs[0]
    if not dist_info.endswith(".dist-info"):
        raise ValueError(f"dist-info directory must use lowercase suffix: {dist_info!r}")
    stem = dist_info[: -len(".dist-info")]
    parts = stem.split("-")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(f"malformed dist-info directory name: {dist_info!r}")
    di_dist, di_ver = parts
    if _normalize_dist_name(di_dist) != _normalize_dist_name(wheel_info.dist):
        raise ValueError(
            f"dist-info distribution {di_dist!r} does not match wheel filename {wheel_info.dist!r}"
        )
    if _normalize_version(di_ver) != _normalize_version(wheel_info.version):
        raise ValueError(
            f"dist-info version {di_ver!r} does not match wheel filename {wheel_info.version!r}"
        )
    return dist_info


def _single_header(parsed, name: str, label: str) -> str:
    values = [v.strip() for v in (parsed.get_all(name) or [])]
    if len(values) != 1 or not values[0]:
        raise ValueError(f"expected single non-empty {name} header in {label}, got {values!r}")
    return values[0]


def _validate_wheel_metadata(
    files: dict[str, _FileEntry],
    dist_info: str,
    wheel_info: _WheelFilename,
) -> None:
    wheel_rel = f"{dist_info}/WHEEL"
    if wheel_rel not in files:
        raise ValueError(f"missing required wheel file: {wheel_rel}")
    text = _decode_utf8_strict(files[wheel_rel].data, wheel_rel)
    parsed = Parser().parsestr(text)
    version_raw = _single_header(parsed, "Wheel-Version", wheel_rel)
    match = _WHEEL_VERSION_RE.match(version_raw)
    if match is None or int(match.group(1)) != 1:
        raise ValueError(f"unsupported or missing Wheel-Version in {wheel_rel}: {version_raw!r}")
    purelib_raw = _single_header(parsed, "Root-Is-Purelib", wheel_rel).lower()
    if purelib_raw not in {"true", "false"}:
        raise ValueError(f"invalid or missing Root-Is-Purelib in {wheel_rel}: {purelib_raw!r}")
    tags = [t.strip() for t in (parsed.get_all("Tag") or []) if t.strip()]
    if not tags:
        raise ValueError(f"missing Tag headers in {wheel_rel}")
    expected_tags = wheel_info.expanded_tags
    seen_py: set[str] = set()
    seen_abi: set[str] = set()
    seen_plat: set[str] = set()
    for tag in tags:
        tag_parts = tag.split("-")
        if len(tag_parts) != 3 or tag not in expected_tags:
            raise ValueError(f"WHEEL Tag {tag!r} does not match filename {wheel_info.raw!r}")
        seen_py.add(tag_parts[0])
        seen_abi.add(tag_parts[1])
        seen_plat.add(tag_parts[2])
    if (
        seen_py != set(wheel_info.py_tags)
        or seen_abi != set(wheel_info.abi_tags)
        or seen_plat != set(wheel_info.plat_tags)
    ):
        raise ValueError(f"WHEEL Tag set does not cover filename tags for {wheel_info.raw!r}")
    build_values = [v.strip() for v in (parsed.get_all("Build") or []) if v.strip()]
    if len(build_values) > 1:
        raise ValueError(f"duplicate Build headers in {wheel_rel}: {build_values!r}")
    build_raw = build_values[0] if build_values else None
    if build_raw != wheel_info.build_tag:
        raise ValueError(
            f"WHEEL Build header {build_raw!r} does not match filename build tag {wheel_info.build_tag!r}"
        )


def _validate_core_metadata(
    files: dict[str, _FileEntry],
    dist_info: str,
    wheel_info: _WheelFilename,
) -> None:
    meta_rel = f"{dist_info}/METADATA"
    if meta_rel not in files:
        raise ValueError(f"missing required wheel file: {meta_rel}")
    text = _decode_utf8_strict(files[meta_rel].data, meta_rel)
    parsed = Parser().parsestr(text)
    _single_header(parsed, "Metadata-Version", meta_rel)
    meta_name = _single_header(parsed, "Name", meta_rel)
    meta_dist_version = _single_header(parsed, "Version", meta_rel)
    if _normalize_dist_name(meta_name) != _normalize_dist_name(wheel_info.dist):
        raise ValueError(
            f"METADATA Name {meta_name!r} does not match wheel filename {wheel_info.dist!r}"
        )
    if _normalize_version(meta_dist_version) != _normalize_version(wheel_info.version):
        raise ValueError(
            f"METADATA Version {meta_dist_version!r} does not match wheel filename {wheel_info.version!r}"
        )


def _validate_record(
    files: dict[str, _FileEntry],
    dist_info: str,
    *,
    verify_digests: bool,
) -> str:
    record_rel = f"{dist_info}/RECORD"
    if record_rel not in files:
        raise ValueError(f"missing required wheel file: {record_rel}")
    text = _decode_utf8_strict(files[record_rel].data, record_rel)
    tracker = _CollisionTracker()
    record_rows: dict[str, tuple[str, str]] = {}
    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
    except csv.Error as exc:
        raise ValueError(f"malformed CSV in {record_rel}: {exc}") from exc
    for row in rows:
        if len(row) != 3:
            raise ValueError(f"RECORD row must have exactly 3 columns, got {row!r}")
        raw_path, rec_hash, rec_size = row
        clean_path, segments = _validate_relpath(raw_path, allow_dir=False)
        tracker.register(segments, is_dir=False)
        if clean_path == record_rel:
            if rec_hash != "" or rec_size != "":
                raise ValueError(f"RECORD self-entry must omit hash and size: {row!r}")
        else:
            if not _SHA256_RECORD_RE.match(rec_hash):
                raise ValueError(f"invalid RECORD hash for {clean_path!r}: {rec_hash!r}")
            if not _SIZE_RECORD_RE.match(rec_size):
                raise ValueError(f"invalid RECORD size for {clean_path!r}: {rec_size!r}")
        record_rows[clean_path] = (rec_hash, rec_size)
    if record_rel not in record_rows:
        raise ValueError(f"RECORD missing its own entry {record_rel!r}")
    actual_paths = set(files.keys())
    listed_paths = set(record_rows.keys())
    unlisted = sorted(actual_paths - listed_paths)
    if unlisted:
        raise ValueError(f"wheel contains files not listed in RECORD: {unlisted!r}")
    missing = sorted(listed_paths - actual_paths)
    if missing:
        raise ValueError(f"RECORD lists missing files: {missing!r}")
    if verify_digests:
        for relpath, entry in files.items():
            if relpath == record_rel:
                continue
            rec_hash, rec_size = record_rows[relpath]
            expected_hash = f"sha256={entry.sha256_b64}"
            if rec_hash != expected_hash:
                raise ValueError(
                    f"RECORD digest mismatch for {relpath!r}: expected {rec_hash!r}, got {expected_hash!r}"
                )
            if int(rec_size) != entry.size:
                raise ValueError(
                    f"RECORD size mismatch for {relpath!r}: expected {rec_size!r}, got {entry.size}"
                )
    return record_rel


def _validate_wheel_contents(
    files: dict[str, _FileEntry],
    wheel_info: _WheelFilename,
    *,
    verify_digests: bool,
) -> tuple[str, str]:
    if not files:
        raise ValueError("wheel contains no files")
    dist_info = _locate_dist_info(files, wheel_info)
    _validate_wheel_metadata(files, dist_info, wheel_info)
    _validate_core_metadata(files, dist_info, wheel_info)
    record_rel = _validate_record(files, dist_info, verify_digests=verify_digests)
    return dist_info, record_rel


def _read_regular_file_nofollow(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError(f"cannot open file safely {path}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"non-regular file encountered: {path}")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _walk_expanded_wheel(expanded: Path) -> dict[str, _FileEntry]:
    tracker = _CollisionTracker()
    files: dict[str, _FileEntry] = {}

    def visit(directory: Path, rel_parts: tuple[str, ...]) -> int:
        try:
            names = sorted(os.listdir(directory))
        except OSError as exc:
            raise ValueError(f"cannot list expanded wheel directory {directory}: {exc}") from exc
        if not names:
            rel_label = "/".join(rel_parts) if rel_parts else expanded.name
            raise ValueError(f"empty directory in expanded wheel: {rel_label!r}")
        file_count = 0
        for name in names:
            rel_raw = "/".join((*rel_parts, name))
            child = directory / name
            try:
                st = os.lstat(child)
            except OSError as exc:
                raise ValueError(f"cannot stat expanded wheel entry {rel_raw!r}: {exc}") from exc
            mode = st.st_mode
            if stat.S_ISLNK(mode):
                raise ValueError(f"symlink not allowed in expanded wheel: {rel_raw!r}")
            if stat.S_ISDIR(mode):
                _clean, segments = _validate_relpath(rel_raw, allow_dir=False)
                tracker.register(segments, is_dir=True)
                sub_count = visit(child, segments)
                if sub_count == 0:
                    raise ValueError(f"empty directory in expanded wheel: {rel_raw!r}")
                file_count += sub_count
            elif stat.S_ISREG(mode):
                clean, segments = _validate_relpath(rel_raw, allow_dir=False)
                tracker.register(segments, is_dir=False)
                data = _read_regular_file_nofollow(child)
                files[clean] = _FileEntry(
                    relpath=clean,
                    data=data,
                    sha256_b64=_sha256_urlsafe_b64(data),
                    size=len(data),
                    is_exec=bool(mode & 0o111),
                )
                file_count += 1
            else:
                raise ValueError(f"special file not allowed in expanded wheel: {rel_raw!r}")
        return file_count

    visit(expanded, ())
    return files


def _render_record(entries: list[_FileEntry], record_rel: str) -> bytes:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    for entry in entries:
        writer.writerow([entry.relpath, f"sha256={entry.sha256_b64}", str(entry.size)])
    writer.writerow([record_rel, "", ""])
    return buf.getvalue().encode("utf-8")


def _deterministic_zip_info(relpath: str, *, is_exec: bool) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(filename=relpath, date_time=FIXED_ZIP_TIMESTAMP)
    info.compress_type = zipfile.ZIP_STORED
    info.create_system = ZIP_CREATE_SYSTEM_UNIX
    info.create_version = ZIP_VERSION_20
    info.extract_version = ZIP_VERSION_20
    info.internal_attr = 0
    mode = 0o755 if is_exec else 0o644
    info.external_attr = (stat.S_IFREG | mode) << 16
    info.extra = b""
    info.comment = b""
    return info


def expand_wheel(wheel: Path, destination: Path) -> None:
    """Validate and unpack a PEP 427 wheel archive into an absent destination directory."""

    wheel = Path(wheel)
    destination = Path(destination)
    try:
        wheel_st = os.lstat(wheel)
    except OSError as exc:
        raise ValueError(f"wheel file does not exist or cannot be stated: {wheel}") from exc
    if stat.S_ISLNK(wheel_st.st_mode):
        raise ValueError(f"wheel input must not be a symlink: {wheel}")
    if not stat.S_ISREG(wheel_st.st_mode):
        raise ValueError(f"wheel input must be a regular file: {wheel}")

    wheel_info = _parse_wheel_filename(wheel.name)
    if destination.name != wheel.name:
        raise ValueError(
            f"destination directory name {destination.name!r} must match wheel filename {wheel.name!r}"
        )

    try:
        os.lstat(destination)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ValueError(f"cannot inspect destination {destination}: {exc}") from exc
    else:
        raise ValueError(f"destination already exists: {destination}")

    parent = destination.parent
    try:
        parent_st = os.stat(parent)
    except FileNotFoundError:
        parent_st = None
    except OSError as exc:
        raise ValueError(f"invalid destination parent {parent}: {exc}") from exc
    if parent_st is not None and not stat.S_ISDIR(parent_st.st_mode):
        raise ValueError(f"destination parent is not a directory: {parent}")

    files: dict[str, _FileEntry] = {}
    explicit_dirs: set[str] = set()
    seen_raw_names: set[str] = set()
    tracker = _CollisionTracker()

    try:
        with zipfile.ZipFile(wheel, "r") as archive:
            for info in archive.infolist():
                if info.filename in seen_raw_names:
                    raise ValueError(f"duplicate zip member in wheel: {info.filename!r}")
                seen_raw_names.add(info.filename)
                if info.flag_bits & 0x1:
                    raise ValueError(f"encrypted zip member not allowed: {info.filename!r}")
                if info.compress_type not in ALLOWED_ZIP_COMPRESSIONS:
                    raise ValueError(
                        f"unsupported zip compression {info.compress_type} for {info.filename!r}"
                    )
                unix_mode = info.external_attr >> 16
                file_type = stat.S_IFMT(unix_mode)
                if info.is_dir():
                    clean_dir, segments = _validate_relpath(info.filename, allow_dir=True)
                    if file_type not in {0, stat.S_IFDIR}:
                        raise ValueError(f"non-directory mode on zip directory {info.filename!r}")
                    with archive.open(info, "r") as stream:
                        extra = stream.read(1)
                    if info.file_size != 0 or extra:
                        raise ValueError(f"directory entry must be empty: {info.filename!r}")
                    tracker.register(segments, is_dir=True)
                    explicit_dirs.add(clean_dir)
                else:
                    clean_path, segments = _validate_relpath(info.filename, allow_dir=False)
                    if file_type == stat.S_IFLNK:
                        raise ValueError(f"symlink member not allowed in wheel: {info.filename!r}")
                    if file_type not in {0, stat.S_IFREG}:
                        raise ValueError(
                            f"non-regular member mode {oct(file_type)} not allowed in wheel: {info.filename!r}"
                        )
                    tracker.register(segments, is_dir=False)
                    with archive.open(info, "r") as stream:
                        data = stream.read()
                    files[clean_path] = _FileEntry(
                        relpath=clean_path,
                        data=data,
                        sha256_b64=_sha256_urlsafe_b64(data),
                        size=len(data),
                        is_exec=bool(unix_mode & 0o111),
                    )
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError) as exc:
        if isinstance(exc, ValueError):
            raise
        raise ValueError(f"invalid wheel zip archive {wheel}: {exc}") from exc

    file_ancestors: set[str] = set()
    for relpath in files:
        parts = relpath.split("/")
        for depth in range(1, len(parts)):
            file_ancestors.add("/".join(parts[:depth]))
    orphan_dirs = sorted(explicit_dirs - file_ancestors)
    if orphan_dirs:
        raise ValueError(f"empty directory entries not allowed in wheel: {orphan_dirs!r}")

    _validate_wheel_contents(files, wheel_info, verify_digests=True)

    parent.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=f".{destination.name}.tmp.", dir=parent))
    try:
        if os.name == "posix":
            os.chmod(stage_dir, 0o755)
        created_dirs: set[Path] = {stage_dir}
        for relpath in sorted(files.keys(), key=lambda p: p.encode("utf-8")):
            entry = files[relpath]
            target = stage_dir / relpath
            for ancestor in reversed(target.parents):
                if ancestor in created_dirs or not ancestor.is_relative_to(stage_dir):
                    continue
                ancestor.mkdir(exist_ok=True)
                if os.name == "posix":
                    os.chmod(ancestor, 0o755)
                created_dirs.add(ancestor)
            target.write_bytes(entry.data)
            if os.name == "posix":
                os.chmod(target, 0o755 if entry.is_exec else 0o644)
        try:
            os.lstat(destination)
        except FileNotFoundError:
            pass
        else:
            raise ValueError(f"destination already exists: {destination}")
        os.rename(stage_dir, destination)
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise


def rebuild_wheel(expanded: Path, output: Path) -> str:
    """Validate an expanded wheel directory and deterministically rebuild a ZIP_STORED wheel."""

    expanded = Path(expanded)
    output = Path(output)
    try:
        exp_st = os.lstat(expanded)
    except OSError as exc:
        raise ValueError(f"expanded wheel directory does not exist: {expanded}") from exc
    if stat.S_ISLNK(exp_st.st_mode):
        raise ValueError(f"expanded wheel path must not be a symlink: {expanded}")
    if not stat.S_ISDIR(exp_st.st_mode):
        raise ValueError(f"expanded wheel path must be a directory: {expanded}")

    wheel_info = _parse_wheel_filename(expanded.name)

    if not output.name or output.name in {".", ".."}:
        raise ValueError(f"invalid output wheel path: {output}")
    try:
        out_st = os.lstat(output)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ValueError(f"cannot inspect output path {output}: {exc}") from exc
    else:
        if stat.S_ISLNK(out_st.st_mode):
            raise ValueError(f"output wheel path must not be a symlink: {output}")
        if stat.S_ISDIR(out_st.st_mode) or not stat.S_ISREG(out_st.st_mode):
            raise ValueError(f"output wheel path must be a regular file path: {output}")

    expanded_real = Path(os.path.realpath(expanded))
    output_real = Path(os.path.realpath(output))
    if output_real == expanded_real or output_real.is_relative_to(expanded_real):
        raise ValueError(f"output wheel path must not be inside expanded directory: {output}")

    out_parent = output.parent
    try:
        parent_st = os.stat(out_parent)
    except FileNotFoundError:
        parent_st = None
    except OSError as exc:
        raise ValueError(f"invalid output parent directory {out_parent}: {exc}") from exc
    if parent_st is not None and not stat.S_ISDIR(parent_st.st_mode):
        raise ValueError(f"output parent is not a directory: {out_parent}")

    files = _walk_expanded_wheel(expanded)
    _dist_info, record_rel = _validate_wheel_contents(files, wheel_info, verify_digests=False)

    non_record = [
        files[rel]
        for rel in sorted(files.keys(), key=lambda p: p.encode("utf-8"))
        if rel != record_rel
    ]
    record_bytes = _render_record(non_record, record_rel)

    out_parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=f".{output.name}.tmp.", dir=out_parent)
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            archive.comment = b""
            for entry in non_record:
                zinfo = _deterministic_zip_info(entry.relpath, is_exec=entry.is_exec)
                archive.writestr(zinfo, entry.data, compress_type=zipfile.ZIP_STORED)
            rec_info = _deterministic_zip_info(record_rel, is_exec=False)
            archive.writestr(rec_info, record_bytes, compress_type=zipfile.ZIP_STORED)

        hasher = hashlib.sha256()
        with tmp_path.open("rb") as stream:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
        digest = hasher.hexdigest()
        os.replace(tmp_path, output)
        return digest
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
