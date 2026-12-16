# Decision record (W2B-2, 2026-11-21):
# - Durable copies flush directory entries through mobe.kernel.fsync_directory
#   instead of opening directories directly with os.open(..., os.O_RDONLY).
"""Private configuration-tree validation and exact snapshot helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path

from mobe.core.runtime.agent.home.config import (
    AgentConfig,
    build_native_projection,
)
from mobe.kernel import (
    fsync_directory,
    harden_private_path,
    ipc_errors,
    path_is_reparse,
    private_metadata_violation,
)


class ConfigRebindError(RuntimeError):
    """Stable operator-facing failure raised by the config rebind saga."""

    def __init__(
        self, code: str, message: str, *, data: dict[str, object] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


def validate_private_tree(source: Path) -> dict[str, object]:
    """Reject ambiguous, shared, linked, or secret-bearing staging trees."""

    source = source.expanduser()
    if not source.is_absolute():
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_INVALID_SOURCE,
            "staging source must be an absolute path",
        )
    try:
        root_stat = source.lstat()
    except FileNotFoundError as error:
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_INVALID_SOURCE,
            f"staging directory does not exist: {source}",
        ) from error
    if _linked(root_stat) or not stat.S_ISDIR(root_stat.st_mode):
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_INVALID_SOURCE,
            "staging source must be a real directory, not a symlink",
        )
    _validate_owner_mode(source, root_stat, directory=True)
    for root, dirs, files in os.walk(source, topdown=True, followlinks=False):
        root_path = Path(root)
        for name in sorted(dirs):
            path = root_path / name
            info = path.lstat()
            if _linked(info) or not stat.S_ISDIR(info.st_mode):
                raise ConfigRebindError(
                    ipc_errors.AGENT_CONFIG_REBIND_SYMLINK,
                    f"configuration tree contains a linked directory: {path.relative_to(source)}",
                )
            _validate_owner_mode(path, info, directory=True)
        for name in sorted(files):
            path = root_path / name
            info = path.lstat()
            if _linked(info) or not stat.S_ISREG(info.st_mode):
                raise ConfigRebindError(
                    ipc_errors.AGENT_CONFIG_REBIND_SYMLINK,
                    f"configuration tree contains a linked or special file: {path.relative_to(source)}",
                )
            _validate_owner_mode(path, info, directory=False)
            _reject_secret_like_content(path, source)
    # The existing authority owns harness mapping/root-file rules. Building all
    # native projections verifies the complete frozen map without duplicating it.
    try:
        manifest = AgentConfig(source=str(source)).freeze_manifest()
        projections = {
            harness: build_native_projection(manifest, harness)
            for harness in ("claude", "codex", "pi")
        }
    except Exception as error:
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_INVALID_MAPPING,
            f"staging configuration mapping is invalid: {error}",
        ) from error
    return {
        "harnesses": sorted(
            harness for harness, projection in projections.items() if projection.items
        ),
        "manifestDigest": manifest.digest,
        "tree": tree_snapshot(source),
    }


def tree_snapshot(root: Path, *, require_private: bool = False) -> dict[str, object]:
    root_info = root.lstat()
    if _linked(root_info) or not stat.S_ISDIR(root_info.st_mode):
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_SYMLINK,
            "configuration tree root must be a real directory",
        )
    if require_private:
        _validate_owner_mode(root, root_info, directory=True)
    root_mode = stat.S_IMODE(root_info.st_mode)
    entries: list[dict[str, object]] = []
    for relative, info, kind in _tree_entries(root):
        path = root / relative
        if require_private:
            if kind == "file" and info.st_nlink != 1:
                raise ConfigRebindError(
                    ipc_errors.AGENT_CONFIG_REBIND_SYMLINK,
                    f"configuration copy contains a hard-linked file: {relative.as_posix()}",
                )
            _validate_owner_mode(path, info, directory=kind == "directory")
        entry: dict[str, object] = {
            "path": relative.as_posix(),
            "kind": kind,
            "mode": stat.S_IMODE(info.st_mode),
        }
        if kind == "file":
            entry.update(
                size=info.st_size,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        entries.append(entry)
    entries.sort(key=lambda entry: str(entry["path"]))
    canonical = json.dumps(
        {"rootMode": root_mode, "entries": entries},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return {
        "digest": hashlib.sha256(b"mobe-config-tree-v1\0" + canonical).hexdigest(),
        "rootMode": root_mode,
        "entries": entries,
    }


def copy_tree_exact(source: Path, target: Path) -> None:
    root_info = source.lstat()
    if _linked(root_info) or not stat.S_ISDIR(root_info.st_mode):
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_SYMLINK,
            "configuration tree root must be a real directory",
        )
    root_mode = stat.S_IMODE(root_info.st_mode)
    target.mkdir(mode=root_mode, parents=False)
    _harden_copy(source, target, root_mode)
    directories = [target]
    for relative, info, kind in _tree_entries(source):
        path = source / relative
        mode = stat.S_IMODE(info.st_mode)
        destination = target / relative
        if kind == "directory":
            destination.mkdir(mode=mode)
            _harden_copy(path, destination, mode)
            directories.append(destination)
        else:
            shutil.copyfile(path, destination, follow_symlinks=False)
            copied = destination.lstat()
            if _entry_kind(copied, relative.as_posix()) != "file":
                raise ConfigRebindError(
                    ipc_errors.AGENT_CONFIG_REBIND_SYMLINK,
                    f"configuration copy is not a regular file: {relative.as_posix()}",
                )
            if stat.S_IMODE(copied.st_mode) & 0o600 != 0o600:
                harden_private_path(destination, mode=0o600)
            with destination.open("r+b") as handle:
                _harden_copy(path, destination, mode)
                os.fsync(handle.fileno())
    for directory in reversed(directories):
        fsync_directory(directory)


def _harden_copy(source: Path, destination: Path, mode: int) -> None:
    harden_private_path(destination, mode=mode)
    if stat.S_IMODE(destination.lstat().st_mode) != mode:
        shutil.copymode(source, destination, follow_symlinks=False)


def same_tree(root: Path, expected: object, *, require_private: bool = False) -> bool:
    if not isinstance(expected, dict):
        return False
    try:
        return tree_snapshot(root, require_private=require_private) == expected
    except (OSError, ConfigRebindError):
        return False


def remove_tree(root: Path) -> None:
    """Remove a managed copy, including read-only files that cannot be unlinked."""

    def retry_readonly_unlink(function, name: str, error: BaseException) -> None:
        if function is not os.unlink or not isinstance(error, PermissionError):
            raise error
        path = Path(name)
        if not _private_copy_location(root, path):
            raise error
        info = path.lstat()
        if (
            not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY
            or not _owned_single_link_file(path, info)
        ):
            raise error
        mode = stat.S_IMODE(info.st_mode)
        follow_symlinks = os.chmod not in os.supports_follow_symlinks
        path.chmod(mode | stat.S_IWUSR, follow_symlinks=follow_symlinks)
        try:
            function(name)
        except OSError:
            if _private_copy_location(root, path):
                current = path.lstat()
                if os.path.samestat(info, current) and _owned_single_link_file(path, current):
                    path.chmod(mode, follow_symlinks=follow_symlinks)
            raise

    try:
        try:
            info = root.lstat()
        except FileNotFoundError:
            return
        if _entry_kind(info, str(root)) != "directory":
            raise NotADirectoryError(str(root))
        for _entry in _tree_entries(root):
            pass
        shutil.rmtree(root, onexc=retry_readonly_unlink)
    except (OSError, ConfigRebindError) as error:
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_CLEANUP_FAILED,
            f"cannot remove the configuration copy {root}: {error}",
        ) from error


def _private_copy_location(root: Path, path: Path) -> bool:
    if root not in path.parents or ".." in path.relative_to(root).parts:
        return False
    for parent in path.parents:
        info = parent.lstat()
        if (
            _linked(info)
            or not stat.S_ISDIR(info.st_mode)
            or private_metadata_violation(parent, info, mode=None) is not None
        ):
            return False
        if parent == root:
            return True
    return False


def _owned_single_link_file(path: Path, info: os.stat_result) -> bool:
    return (
        not _linked(info)
        and stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and private_metadata_violation(path, info, mode=None) is None
    )


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or path_is_reparse(info)


def _entry_kind(info: os.stat_result, relative: str) -> str:
    if not _linked(info):
        if stat.S_ISDIR(info.st_mode):
            return "directory"
        if stat.S_ISREG(info.st_mode):
            return "file"
    raise ConfigRebindError(
        ipc_errors.AGENT_CONFIG_REBIND_SYMLINK,
        f"configuration tree contains a linked or special entry: {relative}",
    )


def _tree_entries(root: Path) -> Iterator[tuple[Path, os.stat_result, str]]:
    pending = [root]
    while pending:
        for path in sorted(pending.pop().iterdir()):
            info = path.lstat()
            relative = path.relative_to(root)
            kind = _entry_kind(info, relative.as_posix())
            yield relative, info, kind
            if kind == "directory":
                pending.append(path)


def _validate_owner_mode(path: Path, info: os.stat_result, *, directory: bool) -> None:
    expected = 0o700 if directory else 0o600
    try:
        violation = private_metadata_violation(path, info, mode=expected)
    except OSError as error:
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_MODE,
            f"cannot verify account privacy for staging entry: {path}",
        ) from error
    if violation is None:
        return
    if violation == "wrong-owner":
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_OWNERSHIP,
            f"configuration entry is not owned by the daemon user: {path}",
        )
    if violation == "unsafe-mode":
        kind = "directory" if directory else "file"
        actual = stat.S_IMODE(info.st_mode)
        message = f"private staging {kind} must have mode {expected:o}, got {actual:o}"
    else:
        message = f"staging entry must be account-private ({violation})"
    raise ConfigRebindError(ipc_errors.AGENT_CONFIG_REBIND_MODE, f"{message}: {path}")


def _reject_secret_like_content(path: Path, root: Path) -> None:
    name = path.name.casefold()
    suspicious_name = name in {
        ".env",
        ".netrc",
        "credentials",
        "credentials.json",
        "secrets.json",
    } or any(
        part in name
        for part in (
            "api_key",
            "apikey",
            "credential",
            "password",
            "private_key",
            "secret",
            "token",
        )
    )
    data = path.read_bytes()
    # Runtime config is textual. NUL-bearing payloads are not a supported
    # harness config and must not bypass the textual secret scanner.
    if b"\x00" in data:
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_INVALID_SOURCE,
            f"configuration file is not text: {path.relative_to(root)}",
        )
    try:
        text = data.decode("utf-8").casefold()
    except UnicodeDecodeError as error:
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_INVALID_SOURCE,
            f"configuration file is not UTF-8 text: {path.relative_to(root)}",
        ) from error
    assignment = re.compile(
        r"(?:^|[^a-z0-9])(?:api[_-]?key|(?:access[_-]?)?token|secret|password|"
        r"private[ _-]?key)[\"']?\s*(?:=|:)",
        re.MULTILINE,
    )
    private_key_block = re.search(
        r"-----begin (?:[a-z0-9]+ )*private key(?: block)?-----", text
    )
    if suspicious_name or assignment.search(text) is not None or private_key_block:
        raise ConfigRebindError(
            ipc_errors.AGENT_CONFIG_REBIND_SECRET_CONTENT,
            f"secret-like content is not allowed in staged configuration: {path.relative_to(root)}",
        )
