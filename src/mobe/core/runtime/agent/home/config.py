# Decision record (W2B-2, 2026-11-21): projection staging/parent hardening uses harden_private_path; whitelists unchanged.
# Decision record (#2639): login names are refused in any case, because macOS and Windows
# would let ``Auth.json`` replace ``auth.json``. For Codex two items whose targets differ
# only in case are refused; other harnesses keep their mapping.
"""Single-source agent config and content-addressed native projections.

The public identity contract stops at :class:`AgentConfig`: one explicit C
directory and no resolution chain.  Manifests, native projection plans and
receipts are internal launch metadata.  They deliberately contain no file
bodies or credential values.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Self

from mobe.core.runtime.ports.interface import (
    NATIVE_CONFIG_MAPPING_VERSION,
    AgentConfigError,
    ConfigManifest,
    ConfigManifestItem,
    ConfigProjectionReceipt,
    NativeConfigProjection,
    NativeProjectionItem,
    verify_native_projection,
)
from mobe.kernel import harden_private_path, path_is_reparse

__all__ = [
    "NATIVE_CONFIG_MAPPING_VERSION",
    "AgentConfig",
    "AgentConfigError",
    "ConfigManifest",
    "ConfigManifestItem",
    "ConfigProjectionReceipt",
    "NativeConfigProjection",
    "NativeProjectionItem",
    "build_native_projection",
    "materialize_native_projection",
    "normalize_agent_config",
    "require_agent_config",
    "validate_agent_config_location",
    "verify_native_projection",
]

_SUPPORTED_HARNESSES = frozenset({"claude", "codex", "pi", "agy"})
_PROJECTION_FILE_MODE = 0o600
_DIGEST_LENGTH = hashlib.sha256().digest_size * 2
_KNOWN_NATIVE_CREDENTIAL_PATHS = {
    "claude": frozenset({".credentials.json"}), "codex": frozenset({"auth.json"}),
    "pi": frozenset({"auth.json", "models.json", "models-store.json"}), "agy": frozenset({"antigravity-oauth-token"}),
}


@dataclass(frozen=True, slots=True)
class AgentConfig:
    """The sole public config shape: one C and explicit-only discovery."""

    source: str
    required: bool = True
    discovery: str = "explicit-only"
    shared_credentials: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        _validate_absolute_path(self.source, "config.sources[0].path")
        if not isinstance(self.required, bool):
            raise AgentConfigError("config.sources[0].required must be a boolean")
        if self.discovery != "explicit-only":
            raise AgentConfigError(
                "config.discovery must be 'explicit-only'; implicit discovery is forbidden"
            )
        normalized: list[tuple[str, str]] = []
        seen: set[str] = set()
        for harness, raw_path in self.shared_credentials:
            if harness not in _SUPPORTED_HARNESSES:
                raise AgentConfigError(
                    f"config.sharedCredentials.{harness} names an unsupported harness"
                )
            if harness in seen:
                raise AgentConfigError(
                    f"config.sharedCredentials.{harness} is duplicated"
                )
            if not isinstance(raw_path, str) or not raw_path:
                raise AgentConfigError(
                    f"config.sharedCredentials.{harness} must be a non-empty path"
                )
            path = Path(raw_path).expanduser()
            if not path.is_absolute():
                raise AgentConfigError(
                    f"config.sharedCredentials.{harness} must be absolute"
                )
            seen.add(harness)
            normalized.append((harness, str(path)))
        object.__setattr__(self, "shared_credentials", tuple(sorted(normalized)))

    def to_json(self) -> dict[str, object]:
        result: dict[str, object] = {
            "sources": [{"path": self.source, "required": self.required}],
            "discovery": self.discovery,
        }
        if self.shared_credentials:
            result["sharedCredentials"] = dict(self.shared_credentials)
        return result

    def shared_credential_path(self, harness: str) -> str | None:
        """Return the operator-designated target without guessing a host path."""

        return dict(self.shared_credentials).get(harness)

    @classmethod
    def from_json(cls, value: object, label: str = "config") -> Self:
        if not isinstance(value, dict):
            raise AgentConfigError(
                f"{label} must be an object, not {type(value).__name__}; "
                "list and resolution-chain config shapes are not supported"
            )
        allowed = {"sources", "discovery", "sharedCredentials"}
        extras = [key for key in value if key not in allowed]
        if extras:
            key = extras[0]
            detail = (
                "resolution chains are not supported"
                if key in {"precedence", "chain", "resolutionChain"}
                else "only sources and discovery are allowed"
            )
            raise AgentConfigError(f"{label}.{key} is not allowed: {detail}")
        sources = value.get("sources")
        if not isinstance(sources, list):
            raise AgentConfigError(
                f"{label}.sources must be a list containing exactly one source"
            )
        if len(sources) != 1:
            violating = f"{label}.sources[1]" if len(sources) > 1 else f"{label}.sources"
            raise AgentConfigError(
                f"{violating} violates the single-path constraint: "
                f"{label}.sources must contain exactly one source"
            )
        source = sources[0]
        if not isinstance(source, dict):
            raise AgentConfigError(f"{label}.sources[0] must be an object with path")
        source_extras = [key for key in source if key not in {"path", "required"}]
        if source_extras:
            key = source_extras[0]
            raise AgentConfigError(
                f"{label}.sources[0].{key} is not allowed; "
                "a source contains only path and required"
            )
        path = source.get("path")
        if not isinstance(path, str) or not path:
            raise AgentConfigError(f"{label}.sources[0].path must be a non-empty string")
        source_path = Path(path).expanduser()
        if not source_path.is_absolute():
            raise AgentConfigError(f"{label}.sources[0].path must be absolute")
        required = source.get("required", True)
        if not isinstance(required, bool):
            raise AgentConfigError(f"{label}.sources[0].required must be a boolean")
        discovery = value.get("discovery")
        if discovery != "explicit-only":
            raise AgentConfigError(
                f"{label}.discovery must be 'explicit-only'; implicit discovery is forbidden"
            )
        raw_shared = value.get("sharedCredentials", {})
        if not isinstance(raw_shared, dict):
            raise AgentConfigError(f"{label}.sharedCredentials must be an object")
        shared: list[tuple[str, str]] = []
        for harness, target in raw_shared.items():
            if not isinstance(harness, str) or not isinstance(target, str):
                raise AgentConfigError(
                    f"{label}.sharedCredentials must map harness names to paths"
                )
            shared.append((harness, target))
        return cls(
            str(source_path),
            required=required,
            shared_credentials=tuple(shared),
        )

    def freeze_manifest(self) -> ConfigManifest:
        """Freeze every regular C file before any native projection is consumed."""

        root = Path(self.source)
        try:
            root_metadata = root.lstat()
        except FileNotFoundError:
            if self.required:
                raise AgentConfigError(
                    f"config.sources[0].path does not exist: {root}"
                ) from None
            return _new_manifest(self.source, (), missing=True)
        except OSError as error:
            raise AgentConfigError(
                f"cannot inspect explicit config source {root}: {error}"
            ) from error
        if stat.S_ISLNK(root_metadata.st_mode):
            raise AgentConfigError("config.sources[0].path must not be a symbolic link")
        if not stat.S_ISDIR(root_metadata.st_mode):
            raise AgentConfigError(f"config.sources[0].path must be a directory: {root}")
        try:
            items = tuple(sorted(_scan_config_tree(root, root), key=lambda item: item.path))
        except OSError as error:
            raise AgentConfigError(
                f"cannot read explicit config source {root}: {error}"
            ) from error
        return _new_manifest(self.source, items, missing=False)

    def verify_manifest(self, expected: ConfigManifest) -> None:
        """Reject source, item, or content drift against a pre-fixed manifest."""

        if expected.source != self.source:
            raise AgentConfigError("config manifest source does not match the explicit C")
        actual = self.freeze_manifest()
        if actual == expected:
            return
        expected_items = {item.path: item for item in expected.items}
        actual_items = {item.path: item for item in actual.items}
        changed = sorted(
            path
            for path in expected_items.keys() | actual_items.keys()
            if expected_items.get(path) != actual_items.get(path)
        )
        item = changed[0] if changed else "manifest root"
        raise AgentConfigError(
            f"config changed after its manifest was fixed: {item}; start a new run"
        )


def normalize_agent_config(value: object) -> AgentConfig | None:
    """Validate one public config value; ``None`` preserves legacy entities."""

    if value is None or isinstance(value, AgentConfig):
        return value
    return AgentConfig.from_json(value)


def require_agent_config(
    value: AgentConfig | None, *, actor: str = "agent"
) -> AgentConfig:
    """Return an explicit C or reject a P2 launch without inventing an empty one."""

    if value is None:
        raise AgentConfigError(
            f"{actor} has no explicit personality config C; P2 launch is unsupported"
        )
    return value


def validate_agent_config_location(
    config: AgentConfig | None,
    *,
    agent_home: Path | None,
    cwd: str | None,
) -> None:
    """Reject C aliases/containment with runtime, secret, state, or cwd roots."""

    if config is None:
        return
    source = _resolved_for_overlap(Path(config.source))
    protected: list[tuple[str, Path]] = []
    if agent_home is not None:
        home = _resolved_for_overlap(agent_home)
        if source == home:
            raise AgentConfigError("config C must not be the whole agent home")
        protected.extend((name, home / name) for name in ("state", "secrets"))
    if cwd is not None:
        protected.append(("cwd", _resolved_for_overlap(Path(cwd).expanduser())))
    for label, path in protected:
        resolved = _resolved_for_overlap(path)
        if _paths_overlap(source, resolved):
            raise AgentConfigError(
                f"config C must not contain, be contained by, or alias agent {label}"
            )


def build_native_projection(
    manifest: ConfigManifest, harness: str
) -> NativeConfigProjection:
    """Map one complete C revision to a provider-native relative file set."""

    _validate_harness(harness)
    selected: list[NativeProjectionItem] = []
    occupied: dict[str, str] = {}
    folded: dict[str, str] = {}
    for item in manifest.items:
        parts = PurePosixPath(item.path).parts
        native_path: str | None
        if len(parts) >= 3 and parts[:2] == ("shared", "skills"):
            native_path = PurePosixPath("skills", *parts[2:]).as_posix()
        elif len(parts) >= 3 and parts[0] == "native" and parts[1] in _SUPPORTED_HARNESSES:
            provider = parts[1]
            provider_path = PurePosixPath(*parts[2:]).as_posix()
            if _is_credential_path(provider, provider_path):
                raise AgentConfigError(
                    f"config item {item.path} maps to credential-bearing native path "
                    f"{provider_path}; authentication must remain outside C"
                )
            native_path = provider_path if provider == harness else None
        else:
            target = f"native/{harness}/{item.path}"
            if parts[:1] == ("skills",) and len(parts) > 1:
                target = f"shared/skills/{PurePosixPath(*parts[1:])}"
            raise AgentConfigError(
                f"config item {item.path} is outside the frozen native/shared "
                f"mapping; move it to config/{target}"
            )
        if native_path is None:
            continue
        prior = occupied.get(native_path)
        if prior is not None:
            raise AgentConfigError(
                f"config items {prior} and {item.path} both map to {native_path}; "
                "native projection has no implicit precedence"
            )
        if harness == "codex":
            twin = folded.setdefault(native_path.casefold(), item.path)
            if twin != item.path:
                raise AgentConfigError(
                    f"config items {twin} and {item.path} map to names that differ only "
                    "in case; macOS and Windows would make them one file, so rename one"
                )
        occupied[native_path] = item.path
        selected.append(
            NativeProjectionItem(item.path, native_path, item.digest, item.size)
        )
    ordered = tuple(sorted(selected, key=lambda item: item.native_path))
    digest = _projection_digest(
        harness, manifest.digest, NATIVE_CONFIG_MAPPING_VERSION, ordered
    )
    return NativeConfigProjection(
        harness=harness,
        source_digest=manifest.digest,
        mapping_version=NATIVE_CONFIG_MAPPING_VERSION,
        items=ordered,
        digest=digest,
    )


def materialize_native_projection(
    config: AgentConfig,
    manifest: ConfigManifest,
    projection: NativeConfigProjection,
    *,
    actor: str,
    entity_token: str,
    projection_root: Path,
    incumbent: ConfigProjectionReceipt | None = None,
) -> ConfigProjectionReceipt:
    """Atomically publish one immutable native projection under an empty path."""

    if projection.source_digest != manifest.digest:
        raise AgentConfigError("native projection was built for another C revision")
    if projection != build_native_projection(manifest, projection.harness):
        raise AgentConfigError("native projection does not match the frozen mapping")
    config.verify_manifest(manifest)
    target = Path(projection_root)
    if not target.is_absolute():
        raise AgentConfigError("native projection root must be absolute")
    parent = target.parent
    _validate_publish_parent(parent)
    if target.exists() or target.is_symlink():
        expected_receipt = _projection_receipt(actor, entity_token, projection, target)
        if incumbent != expected_receipt:
            raise AgentConfigError(
                "native projection root already exists without a matching "
                "incarnation-bound receipt"
            )
        verify_native_projection(projection, target)
        return incumbent
    if incumbent is not None:
        raise AgentConfigError(
            "native projection receipt exists but its projection root is missing"
        )

    stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=parent))
    harden_private_path(stage, mode=0o700)
    published = False
    try:
        source_root = Path(config.source)
        expected = {item.path: item for item in manifest.items}
        for item in projection.items:
            manifest_item = expected[item.source_path]
            body = _read_regular_file(source_root, item.source_path)
            if len(body) != manifest_item.size or _sha256(body) != manifest_item.digest:
                raise AgentConfigError(
                    f"config changed after its manifest was fixed: {item.source_path}; "
                    "start a new run"
                )
            destination = stage.joinpath(*PurePosixPath(item.native_path).parts)
            _mkdir_projection_parents(stage, destination.parent)
            descriptor = os.open(
                destination,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                _PROJECTION_FILE_MODE,
            )
            try:
                with os.fdopen(descriptor, "wb", closefd=False) as stream:
                    stream.write(body)
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                os.close(descriptor)
        config.verify_manifest(manifest)
        try:
            os.rename(stage, target)
        except FileExistsError as error:
            raise AgentConfigError(
                "native projection root appeared before atomic publication"
            ) from error
        else:
            published = True
        verify_native_projection(projection, target)
        return _projection_receipt(actor, entity_token, projection, target)
    finally:
        if not published and stage.exists():
            shutil.rmtree(stage)


def _scan_config_tree(root: Path, directory: Path) -> list[ConfigManifestItem]:
    items: list[ConfigManifestItem] = []
    with os.scandir(directory) as entries:
        for entry in entries:
            candidate = Path(entry.path)
            relative = candidate.relative_to(root).as_posix()
            metadata = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(metadata.st_mode) or path_is_reparse(metadata):
                raise AgentConfigError(f"config item {relative} must not be a symbolic link")
            if stat.S_ISDIR(metadata.st_mode):
                items.extend(_scan_config_tree(root, candidate))
                continue
            if not stat.S_ISREG(metadata.st_mode):
                raise AgentConfigError(f"config item {relative} must be a regular file")
            credential = _known_credential_native_path(relative)
            if credential is not None:
                raise AgentConfigError(
                    f"config item {relative} maps to credential-bearing native path "
                    f"{credential}; authentication must remain outside C"
                )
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


def _validate_publish_parent(parent: Path) -> None:
    try:
        metadata = parent.lstat()
    except OSError as error:
        raise AgentConfigError(f"cannot inspect projection parent: {error}") from error
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise AgentConfigError("projection parent must be a real directory")


def _mkdir_projection_parents(root: Path, directory: Path) -> None:
    current = root
    for part in directory.relative_to(root).parts:
        current = current / part
        try:
            current.mkdir(mode=0o700)
        except FileExistsError:
            metadata = current.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise AgentConfigError(
                    f"native projection parent {current.name} must be a real directory"
                ) from None
        harden_private_path(current, mode=0o700)


def _projection_receipt(
    actor: str,
    entity_token: str,
    projection: NativeConfigProjection,
    root: Path,
) -> ConfigProjectionReceipt:
    return ConfigProjectionReceipt(
        actor=actor,
        entity_token=entity_token,
        source_digest=projection.source_digest,
        harness=projection.harness,
        mapping_version=projection.mapping_version,
        projection_digest=projection.digest,
        projection_root=str(root),
        items=projection.items,
    )


def _new_manifest(
    source: str, items: tuple[ConfigManifestItem, ...], *, missing: bool
) -> ConfigManifest:
    return ConfigManifest(
        source=source,
        items=items,
        digest=_manifest_digest(source, items, missing),
        missing=missing,
    )


def _manifest_digest(
    source: str, items: tuple[ConfigManifestItem, ...], missing: bool
) -> str:
    return _digest_json({"source": source, "items": [item.to_json() for item in items], "missing": missing})


def _projection_digest(
    harness: str, source_digest: str, mapping_version: str, items: tuple[NativeProjectionItem, ...]
) -> str:
    return _digest_json({"harness": harness, "sourceDigest": source_digest, "mappingVersion": mapping_version, "items": [item.to_json() for item in items]})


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


def _known_credential_native_path(relative: str) -> str | None:
    parts = PurePosixPath(relative).parts
    if len(parts) < 3 or parts[0] != "native":
        return None
    provider = parts[1]
    if provider not in _SUPPORTED_HARNESSES:
        return None
    native_path = PurePosixPath(*parts[2:]).as_posix()
    return native_path if _is_credential_path(provider, native_path) else None


def _is_credential_path(provider: str, native_path: str) -> bool:
    return native_path.casefold() in _KNOWN_NATIVE_CREDENTIAL_PATHS[provider]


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


def _resolved_for_overlap(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _paths_overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents
