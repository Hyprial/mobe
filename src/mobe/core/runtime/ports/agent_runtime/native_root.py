# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - NativeCredentialError, native_secrets_root, and
#   prepare_legacy_claude_native_root moved from
#   core/runtime/agent/home/native_credential into
#   core/runtime/ports/agent_runtime so harness adapters consume them via the
#   runtime.ports public face without importing runtime.agent.impl.
"""Native credential root path helper, error type, and legacy root preparation."""

from __future__ import annotations

import errno
import os
import stat
import uuid
from pathlib import Path

from mobe.kernel import ipc_errors, manysys

__all__ = [
    "NativeCredentialError",
    "native_secrets_root",
    "prepare_legacy_claude_native_root",
]

_CLAUDE_LAUNCH_PROVISIONED = ".mobe-launch-provisioned"


class NativeCredentialError(Exception):
    """Refusal to install or prepare a native credential; ``code`` is CLI-facing."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def native_secrets_root(agent_home: Path, harness: str) -> Path:
    """The canonical directory the runtime reads for ``harness``."""

    return Path(agent_home) / "secrets" / "native" / harness


def prepare_legacy_claude_native_root(agent_home: Path) -> tuple[Path, bool]:
    """Publish a private root with negative provenance before making it visible."""

    home = Path(agent_home)
    _require_real_directory(home, is_home=True)
    native_parent = home
    for part in ("secrets", "native"):
        native_parent = _ensure_child_directory(native_parent / part, create=True)
        assert native_parent is not None
    root = native_parent / "claude"
    temporary: Path | None = None
    try:
        if _lstat_entry(root) is None:
            temporary = native_parent / f".claude-launch-{uuid.uuid4().hex}"
            temporary.mkdir(mode=0o700)
            _require_real_directory(temporary)
            _create_private_at(_CLAUDE_LAUNCH_PROVISIONED, b"", temporary)
            manysys.fsync_directory(temporary)
            try:
                os.rename(temporary, root)
                temporary = None
                manysys.fsync_directory(native_parent)
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY, errno.EACCES) and _lstat_entry(root) is None:
                    raise
        _require_real_directory(root)
        provisioned = _lstat_at(_CLAUDE_LAUNCH_PROVISIONED, root) is not None
        return root, provisioned
    finally:
        if temporary is not None:
            _unlink_quietly(_CLAUDE_LAUNCH_PROVISIONED, temporary)
            try:
                temporary.rmdir()
            except FileNotFoundError:
                pass


def _ensure_child_directory(shown: Path, *, create: bool) -> Path | None:
    metadata = _lstat_entry(shown)
    if metadata is None:
        if not create:
            return None
        try:
            shown.mkdir(mode=0o700)
        except OSError as error:
            raise NativeCredentialError(
                ipc_errors.PROVIDER_UNSAFE_PATH,
                f"cannot create {shown}: {error.strerror}",
            ) from error
        metadata = _lstat_entry(shown)
    if metadata is None or stat.S_ISLNK(metadata.st_mode) or manysys.path_is_reparse(metadata) or not stat.S_ISDIR(metadata.st_mode):
        raise NativeCredentialError(
            ipc_errors.PROVIDER_UNSAFE_PATH,
            f"{shown} is a symlink or not a directory; refusing to follow it",
        )
    return shown


def _require_real_directory(shown: Path, *, is_home: bool = False) -> None:
    try:
        metadata = shown.lstat()
    except OSError as error:
        if is_home:
            raise NativeCredentialError(
                ipc_errors.PROVIDER_UNSAFE_PATH,
                f"agent home {shown} is not a real directory ({error.strerror})",
            ) from error
        raise _unsafe(shown, error) from error
    if stat.S_ISLNK(metadata.st_mode) or manysys.path_is_reparse(metadata) or not stat.S_ISDIR(metadata.st_mode):
        raise NativeCredentialError(
            ipc_errors.PROVIDER_UNSAFE_PATH,
            f"{shown} is a symlink or not a directory; refusing to follow it",
        )


def _unsafe(shown: Path, error: OSError) -> NativeCredentialError:
    if error.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
        return NativeCredentialError(
            ipc_errors.PROVIDER_UNSAFE_PATH,
            f"{shown} is a symlink or not a directory; refusing to follow it",
        )
    return NativeCredentialError(
        ipc_errors.PROVIDER_UNSAFE_PATH, f"cannot open {shown}: {error.strerror}"
    )


def _lstat_entry(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise _unsafe(path, error) from error


def _lstat_at(name: str, directory: Path) -> os.stat_result | None:
    return _lstat_entry(directory / name)


def _create_private_at(name: str, content: bytes, directory: Path) -> None:
    target = directory / name
    with open(target, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        descriptor = stream.fileno()
        view = memoryview(content)
        while view:
            written = os.write(descriptor, view)
            view = view[written:]
        os.fsync(descriptor)


def _unlink_quietly(name: str, directory: Path) -> None:
    target = directory / name
    metadata = _lstat_at(name, directory)
    if metadata is None:
        return
    if stat.S_ISDIR(metadata.st_mode) and not stat.S_ISLNK(metadata.st_mode) and manysys.path_is_reparse(metadata):
        manysys.unlink_directory_link(target)
        return
    try:
        target.unlink()
    except FileNotFoundError:
        pass
