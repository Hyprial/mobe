# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - Pure agent config manifest, native projection, receipt value types and
#   stateless projection verification moved from core/runtime/agent/home/config
#   into core/runtime/ports/agent_runtime so harness adapters consume them
#   through the runtime.ports public face without importing runtime.agent.impl.
# - Runtime-writable native paths (.claude.json and its atomic write temp
#   files) remain seeded from C with presence/mode verification only.
"""Agent config manifest, projection, and receipt value types."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Self

from mobe.kernel import ipc_errors, path_is_reparse, private_metadata_violation

__all__ = [
    "NATIVE_CONFIG_MAPPING_VERSION",
    "AgentConfigError",
    "ConfigManifest",
    "ConfigManifestItem",
    "ConfigProjectionReceipt",
    "NativeConfigProjection",
    "NativeProjectionItem",
    "verify_native_projection",
]

NATIVE_CONFIG_MAPPING_VERSION = "agent-home-p2-native-v1"
_SUPPORTED_HARNESSES = frozenset({"claude", "codex", "pi", "agy"})
_PROJECTION_RECEIPT_SCHEMA = 1
_PROJECTION_FILE_MODE = 0o600
_DIGEST_LENGTH = hashlib.sha256().digest_size * 2
_RUNTIME_WRITABLE_NATIVE_PATHS = {"claude": frozenset({".claude.json"})}
_RUNTIME_WRITE_TEMP = {"claude": re.compile(r"\.claude\.json\.tmp\.\d+\.[0-9a-f]+")}


class AgentConfigError(ValueError):
    """A config shape, source, or frozen-projection violation."""

    code = ipc_errors.INVALID_ARGUMENT


@dataclass(frozen=True, slots=True)
class ConfigManifestItem:
    """One regular file frozen relative to the explicit config root."""

    path: str
    digest: str
    size: int

    def __post_init__(self) -> None:
        _validate_relative_path(self.path, "manifest item path")
        _validate_digest(self.digest, "manifest item digest")
        if not isinstance(self.size, int) or isinstance(self.size, bool) or self.size < 0:
            raise AgentConfigError("manifest item size must be a non-negative integer")

    def to_json(self) -> dict[str, object]:
        return {"path": self.path, "digest": self.digest, "size": self.size}

    @classmethod
    def from_json(cls, value: object, label: str = "manifest.items[]") -> Self:
        item = _exact_object(value, {"path", "digest", "size"}, label)
        return cls(
            path=_nonempty_string(item.get("path"), f"{label}.path"),
            digest=_nonempty_string(item.get("digest"), f"{label}.digest"),
            size=_integer(item.get("size"), f"{label}.size"),
        )


@dataclass(frozen=True, slots=True)
class ConfigManifest:
    """Pre-consumption snapshot of the complete explicit config root."""

    source: str
    items: tuple[ConfigManifestItem, ...]
    digest: str
    missing: bool = False

    def __post_init__(self) -> None:
        _validate_absolute_path(self.source, "manifest source")
        _validate_digest(self.digest, "manifest digest")
        if self.missing and self.items:
            raise AgentConfigError("a missing config manifest cannot contain items")
        if tuple(sorted(self.items, key=lambda item: item.path)) != self.items:
            raise AgentConfigError("config manifest items must be sorted by path")
        if len({item.path for item in self.items}) != len(self.items):
            raise AgentConfigError("config manifest item paths must be unique")
        expected = _manifest_digest(self.source, self.items, self.missing)
        if self.digest != expected:
            raise AgentConfigError("config manifest digest does not match its fields")

    @property
    def revision(self) -> str:
        return self.digest

    def to_json(self) -> dict[str, object]:
        return {
            "source": self.source,
            "items": [item.to_json() for item in self.items],
            "digest": self.digest,
            "missing": self.missing,
        }

    @classmethod
    def from_json(cls, value: object, label: str = "manifest") -> Self:
        raw = _exact_object(value, {"source", "items", "digest", "missing"}, label)
        raw_items = raw.get("items")
        if not isinstance(raw_items, list):
            raise AgentConfigError(f"{label}.items must be a list")
        missing = raw.get("missing")
        if not isinstance(missing, bool):
            raise AgentConfigError(f"{label}.missing must be a boolean")
        return cls(
            source=_nonempty_string(raw.get("source"), f"{label}.source"),
            items=tuple(
                ConfigManifestItem.from_json(item, f"{label}.items[{index}]")
                for index, item in enumerate(raw_items)
            ),
            digest=_nonempty_string(raw.get("digest"), f"{label}.digest"),
            missing=missing,
        )


@dataclass(frozen=True, slots=True)
class NativeProjectionItem:
    """One frozen C item and its native-relative destination."""

    source_path: str
    native_path: str
    digest: str
    size: int

    def __post_init__(self) -> None:
        _validate_relative_path(self.source_path, "projection source path")
        _validate_relative_path(self.native_path, "projection native path")
        _validate_digest(self.digest, "projection item digest")
        if not isinstance(self.size, int) or isinstance(self.size, bool) or self.size < 0:
            raise AgentConfigError("projection item size must be a non-negative integer")

    def to_json(self) -> dict[str, object]:
        return {
            "sourcePath": self.source_path,
            "nativePath": self.native_path,
            "digest": self.digest,
            "size": self.size,
        }

    @classmethod
    def from_json(cls, value: object, label: str = "projection.items[]") -> Self:
        raw = _exact_object(
            value, {"sourcePath", "nativePath", "digest", "size"}, label
        )
        return cls(
            source_path=_nonempty_string(raw.get("sourcePath"), f"{label}.sourcePath"),
            native_path=_nonempty_string(raw.get("nativePath"), f"{label}.nativePath"),
            digest=_nonempty_string(raw.get("digest"), f"{label}.digest"),
            size=_integer(raw.get("size"), f"{label}.size"),
        )


@dataclass(frozen=True, slots=True)
class NativeConfigProjection:
    """Deterministic C-to-native mapping plan, before filesystem publication."""

    harness: str
    source_digest: str
    mapping_version: str
    items: tuple[NativeProjectionItem, ...]
    digest: str

    def __post_init__(self) -> None:
        _validate_harness(self.harness)
        _validate_digest(self.source_digest, "projection source digest")
        if self.mapping_version != NATIVE_CONFIG_MAPPING_VERSION:
            raise AgentConfigError("unsupported native config mapping version")
        if tuple(sorted(self.items, key=lambda item: item.native_path)) != self.items:
            raise AgentConfigError("native projection items must be sorted by native path")
        if len({item.native_path for item in self.items}) != len(self.items):
            raise AgentConfigError("native projection paths must be unique")
        _validate_digest(self.digest, "projection digest")
        if self.digest != _projection_digest(
            self.harness, self.source_digest, self.mapping_version, self.items
        ):
            raise AgentConfigError("native projection digest does not match its fields")

    def to_json(self) -> dict[str, object]:
        return {
            "harness": self.harness,
            "sourceDigest": self.source_digest,
            "mappingVersion": self.mapping_version,
            "items": [item.to_json() for item in self.items],
            "digest": self.digest,
        }

    @classmethod
    def from_json(cls, value: object, label: str = "projection") -> Self:
        raw = _exact_object(
            value,
            {"harness", "sourceDigest", "mappingVersion", "items", "digest"},
            label,
        )
        raw_items = raw.get("items")
        if not isinstance(raw_items, list):
            raise AgentConfigError(f"{label}.items must be a list")
        return cls(
            harness=_nonempty_string(raw.get("harness"), f"{label}.harness"),
            source_digest=_nonempty_string(
                raw.get("sourceDigest"), f"{label}.sourceDigest"
            ),
            mapping_version=_nonempty_string(
                raw.get("mappingVersion"), f"{label}.mappingVersion"
            ),
            items=tuple(
                NativeProjectionItem.from_json(item, f"{label}.items[{index}]")
                for index, item in enumerate(raw_items)
            ),
            digest=_nonempty_string(raw.get("digest"), f"{label}.digest"),
        )


@dataclass(frozen=True, slots=True)
class ConfigProjectionReceipt:
    """Internal incarnation-bound receipt for one atomic projection publish."""

    actor: str
    entity_token: str
    source_digest: str
    harness: str
    mapping_version: str
    projection_digest: str
    projection_root: str
    items: tuple[NativeProjectionItem, ...]

    def __post_init__(self) -> None:
        if not self.actor or not self.entity_token:
            raise AgentConfigError("projection receipt identity must not be blank")
        _validate_digest(self.source_digest, "receipt source digest")
        _validate_harness(self.harness)
        if self.mapping_version != NATIVE_CONFIG_MAPPING_VERSION:
            raise AgentConfigError("unsupported projection receipt mapping version")
        _validate_digest(self.projection_digest, "receipt projection digest")
        _validate_absolute_path(self.projection_root, "receipt projection root")
        if tuple(sorted(self.items, key=lambda item: item.native_path)) != self.items:
            raise AgentConfigError("projection receipt items must be sorted")
        if self.projection_digest != _projection_digest(
            self.harness, self.source_digest, self.mapping_version, self.items
        ):
            raise AgentConfigError("projection receipt digest does not match its items")

    def to_json(self) -> dict[str, object]:
        return {
            "schemaVersion": _PROJECTION_RECEIPT_SCHEMA,
            "actor": self.actor,
            "entityToken": self.entity_token,
            "sourceDigest": self.source_digest,
            "harness": self.harness,
            "mappingVersion": self.mapping_version,
            "projectionDigest": self.projection_digest,
            "projectionRoot": self.projection_root,
            "items": [item.to_json() for item in self.items],
        }

    @classmethod
    def from_json(cls, value: object, label: str = "projectionReceipt") -> Self:
        raw = _exact_object(
            value,
            {
                "schemaVersion",
                "actor",
                "entityToken",
                "sourceDigest",
                "harness",
                "mappingVersion",
                "projectionDigest",
                "projectionRoot",
                "items",
            },
            label,
        )
        if raw.get("schemaVersion") != _PROJECTION_RECEIPT_SCHEMA:
            raise AgentConfigError("unsupported config projection receipt")
        raw_items = raw.get("items")
        if not isinstance(raw_items, list):
            raise AgentConfigError(f"{label}.items must be a list")
        return cls(
            actor=_nonempty_string(raw.get("actor"), f"{label}.actor"),
            entity_token=_nonempty_string(
                raw.get("entityToken"), f"{label}.entityToken"
            ),
            source_digest=_nonempty_string(
                raw.get("sourceDigest"), f"{label}.sourceDigest"
            ),
            harness=_nonempty_string(raw.get("harness"), f"{label}.harness"),
            mapping_version=_nonempty_string(
                raw.get("mappingVersion"), f"{label}.mappingVersion"
            ),
            projection_digest=_nonempty_string(
                raw.get("projectionDigest"), f"{label}.projectionDigest"
            ),
            projection_root=_nonempty_string(
                raw.get("projectionRoot"), f"{label}.projectionRoot"
            ),
            items=tuple(
                NativeProjectionItem.from_json(item, f"{label}.items[{index}]")
                for index, item in enumerate(raw_items)
            ),
        )


def _require_projection_private(
    path: Path, metadata: os.stat_result, *, mode: int, inspect: str, label: str
) -> None:
    try:
        violation = private_metadata_violation(path, metadata, mode=mode)
    except OSError as error:
        raise AgentConfigError(f"cannot inspect {inspect} privacy: {error}") from error
    if violation is not None:
        raise AgentConfigError(
            f"{label} mode must be {mode:04o}"
            if violation == "unsafe-mode"
            else f"{label} must be account-private ({violation})"
        )


def verify_native_projection(
    projection: NativeConfigProjection, projection_root: Path
) -> None:
    """Verify the complete published tree and its private permissions."""

    root = Path(projection_root)
    try:
        metadata = root.lstat()
    except OSError as error:
        raise AgentConfigError(f"cannot inspect native projection root: {error}") from error
    if stat.S_ISLNK(metadata.st_mode) or path_is_reparse(metadata) or not stat.S_ISDIR(metadata.st_mode):
        raise AgentConfigError("native projection root must be a real directory")
    _require_projection_private(
        root, metadata, mode=0o700, inspect="native projection root", label="native projection root"
    )
    keep = _RUNTIME_WRITABLE_NATIVE_PATHS.get(projection.harness, frozenset())
    temp = _RUNTIME_WRITE_TEMP.get(projection.harness)
    scanned = _scan_projection_tree(root, root)
    rows = [(i.path, i.digest, i.size) for i in scanned if not (temp and temp.fullmatch(i.path))]
    actual = tuple(sorted((p, "", 0) if p in keep else (p, d, n) for p, d, n in rows))
    planned = [(i.native_path, i.digest, i.size) for i in projection.items]
    expected = tuple(sorted((p, "", 0) if p in keep else (p, d, n) for p, d, n in planned))
    if actual == expected:
        return
    expected_items = {item[0]: item for item in expected}
    actual_items = {item[0]: item for item in actual}
    changed = sorted(
        path
        for path in expected_items.keys() | actual_items.keys()
        if expected_items.get(path) != actual_items.get(path)
    )
    item = changed[0] if changed else "projection root"
    raise AgentConfigError(f"native projection drifted after publication: {item}")


def _scan_projection_tree(root: Path, directory: Path) -> list[ConfigManifestItem]:
    items: list[ConfigManifestItem] = []
    with os.scandir(directory) as entries:
        for entry in entries:
            candidate = Path(entry.path)
            relative = candidate.relative_to(root).as_posix()
            metadata = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(metadata.st_mode) or path_is_reparse(metadata):
                raise AgentConfigError(
                    f"native projection item {relative} must not be a symbolic link"
                )
            is_directory = stat.S_ISDIR(metadata.st_mode)
            if not is_directory and not stat.S_ISREG(metadata.st_mode):
                raise AgentConfigError(f"native projection item {relative} must be a regular file")
            _require_projection_private(
                candidate,
                metadata,
                mode=0o700 if is_directory else _PROJECTION_FILE_MODE,
                inspect=f"native projection item {relative}",
                label=f"native projection {'directory' if is_directory else 'item'} {relative}",
            )
            if is_directory:
                items.extend(_scan_projection_tree(root, candidate))
                continue
            body = _read_regular_file(root, relative)
            items.append(ConfigManifestItem(relative, _sha256(body), len(body)))
    return items


def _read_regular_file(root: Path, relative: str) -> bytes:
    _validate_relative_path(relative, "config item path")
    candidate = root.joinpath(*PurePosixPath(relative).parts)
    _validate_no_symlink_components(root, candidate.parent)
    try:
        before = candidate.lstat()
    except OSError as error:
        raise AgentConfigError(f"cannot inspect config item {relative}: {error}") from error
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
        raise AgentConfigError(f"config item {relative} must be a regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(candidate, flags)
    except OSError as error:
        raise AgentConfigError(f"cannot read config item {relative}: {error}") from error
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or (
            opened.st_dev,
            opened.st_ino,
        ) != (before.st_dev, before.st_ino):
            raise AgentConfigError(f"config item {relative} changed while being opened")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    body = b"".join(chunks)
    if (
        (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        or len(body) != after.st_size
    ):
        raise AgentConfigError(f"config item {relative} changed while being read")
    return body


def _validate_no_symlink_components(root: Path, directory: Path) -> None:
    current = root
    try:
        root_metadata = current.lstat()
    except OSError as error:
        raise AgentConfigError(f"cannot inspect config root: {error}") from error
    if stat.S_ISLNK(root_metadata.st_mode) or not stat.S_ISDIR(root_metadata.st_mode):
        raise AgentConfigError("config root must be a real directory")
    for part in directory.relative_to(root).parts:
        current = current / part
        try:
            metadata = current.lstat()
        except OSError as error:
            raise AgentConfigError(f"cannot inspect config directory {part}: {error}") from error
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise AgentConfigError(f"config directory {part} must be a real directory")


def _manifest_digest(
    source: str, items: tuple[ConfigManifestItem, ...], missing: bool
) -> str:
    return _digest_json({"source": source, "items": [item.to_json() for item in items], "missing": missing})


def _projection_digest(
    harness: str, source_digest: str, mapping_version: str, items: tuple[NativeProjectionItem, ...]
) -> str:
    return _digest_json({
        "harness": harness,
        "sourceDigest": source_digest,
        "mappingVersion": mapping_version,
        "items": [item.to_json() for item in items],
    })


def _digest_json(value: object) -> str:
    body = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return _sha256(body)


def _sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _exact_object(value: object, keys: set[str], label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise AgentConfigError(f"{label} must be an object")
    extras = [key for key in value if key not in keys]
    missing = [key for key in keys if key not in value]
    if extras:
        raise AgentConfigError(f"{label}.{extras[0]} is not allowed")
    if missing:
        raise AgentConfigError(f"{label}.{missing[0]} is required")
    return value


def _validate_harness(value: str) -> None:
    if value not in _SUPPORTED_HARNESSES:
        raise AgentConfigError(
            f"unsupported native projection harness {value!r}; "
            f"expected one of {sorted(_SUPPORTED_HARNESSES)}"
        )


def _validate_absolute_path(value: str, label: str) -> None:
    if not isinstance(value, str) or not value or not Path(value).is_absolute():
        raise AgentConfigError(f"{label} must be an absolute path")


def _validate_relative_path(value: str, label: str) -> None:
    if not isinstance(value, str) or not value:
        raise AgentConfigError(f"{label} must be a non-empty relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise AgentConfigError(f"{label} must be a normalized relative path")
    if path.as_posix() != value:
        raise AgentConfigError(f"{label} must use normalized POSIX separators")


def _validate_digest(value: str, label: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != _DIGEST_LENGTH
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise AgentConfigError(f"{label} must be a lowercase SHA-256 hex digest")


def _nonempty_string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise AgentConfigError(f"{label} must be a non-empty string")
    return value


def _integer(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise AgentConfigError(f"{label} must be an integer")
    return value
