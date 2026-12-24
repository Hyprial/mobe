"""Writing mobe's own files into a Codex home, and nothing else.

Decision record (#2639, docs/design/hc-only-agents/design.md section 4.1):
- A file the config source names is always replaced as a whole. A link in its place
  is replaced, never written through. A linked parent folder is refused, because the
  file would land outside the Codex home, and so is a folder in the file's place. A
  link to a folder counts as a folder: replacing it would drop the ``sessions`` link
  when the source names a file ``sessions``.
- A file that left the source is deleted only when the record names it and its bytes
  are still those mobe wrote. Everything else stays; folders always stay.
- The record holds path and SHA-256 of the bytes written, which differ from the source
  for a custom model vendor. ``ConfigProjectionReceipt`` cannot carry that: it is
  rebuilt from the source at each start and never stored. The record lies beside the
  published revisions, outside CODEX_HOME, because older releases refuse to start when
  they find a file they do not know there.
- A missing or unreadable record means "mobe wrote nothing": files stay.
- Order: delete, record, write. After a crash the record can name bytes that were not
  written yet, and then the file on disk does not match and is kept.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from mobe.kernel import (
    PrivateAccessUnsupported,
    harden_private_path,
    path_is_reparse,
    private_metadata_violation,
    read_private_file,
    write_private_file_atomic,
)

from .errors import CodexAgentHomeError

_RECORD_SCHEMA = 1


def _privacy_violation(path: Path, metadata: os.stat_result, *, label: str) -> str | None:
    try:
        return private_metadata_violation(path, metadata, mode=0o700)
    except OSError as error:
        raise CodexAgentHomeError(
            f"{label} cannot be inspected for private access"
        ) from error


def private_directory(path: Path, label: str) -> None:
    try:
        metadata = path.lstat()
    except OSError as error:
        raise CodexAgentHomeError(f"{label} is unreadable") from error
    if (
        not _is_real_directory(metadata)
        or _privacy_violation(path, metadata, label=label) is not None
    ):
        raise CodexAgentHomeError(f"{label} must be an owner-private directory")


def _is_real_directory(metadata: os.stat_result) -> bool:
    return stat.S_ISDIR(metadata.st_mode) and not path_is_reparse(metadata)


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _digest_on_disk(path: Path) -> str | None:
    """Digest of a private regular file; None for anything else, links included."""

    try:
        return _digest(read_private_file(path)[0])
    except (OSError, PrivateAccessUnsupported):
        return None


def _below_real_directories(native_root: Path, relative: str) -> bool:
    current = native_root
    for part in PurePosixPath(relative).parts[:-1]:
        current = current / part
        try:
            if not _is_real_directory(current.lstat()):
                return False
        except OSError:
            return False
    return True


def _read_record(record: Path) -> dict[str, str]:
    try:
        value = json.loads(read_private_file(record)[0])
    except (OSError, PrivateAccessUnsupported, ValueError):
        return {}
    files = value.get("files") if isinstance(value, dict) else None
    if not isinstance(files, dict) or value.get("schemaVersion") != _RECORD_SCHEMA:
        return {}
    for relative, digest in files.items():
        path = PurePosixPath(relative)
        if (
            not isinstance(digest, str)
            or not path.parts
            or path.is_absolute()
            or ".." in path.parts
        ):
            return {}
    return files


def _write(native_root: Path, relative: str, body: bytes) -> None:
    current = native_root
    for part in PurePosixPath(relative).parts[:-1]:
        current = current / part
        label = f"Codex home folder {current.relative_to(native_root).as_posix()}"
        try:
            current.mkdir(mode=0o700, exist_ok=True)
            metadata = current.lstat()
            if not _is_real_directory(metadata):
                raise CodexAgentHomeError(
                    f"{label} is a link; mobe cannot write {relative} through it"
                )
            if _privacy_violation(current, metadata, label=label) is not None:
                harden_private_path(current, mode=0o700)
        except (OSError, PrivateAccessUnsupported) as error:
            raise CodexAgentHomeError(
                f"{label} cannot be prepared for {relative}: {error}"
            ) from error
    target = native_root / relative
    if target.is_dir():
        raise CodexAgentHomeError(
            f"cannot write Codex home file {relative}: a folder is in its place"
        )
    if _digest_on_disk(target) == _digest(body):
        return
    try:
        write_private_file_atomic(target, body)
    except (OSError, PrivateAccessUnsupported) as error:
        raise CodexAgentHomeError(
            f"cannot write Codex home file {relative}: {error}"
        ) from error


def write_codex_files(
    native_root: Path, files: Mapping[str, bytes], *, record: Path
) -> tuple[str, ...]:
    """Make *files* mobe's files; return dropped ones kept because they changed."""

    previous = _read_record(record)
    kept: list[str] = []
    for relative in sorted(previous.keys() - files.keys()):
        target = native_root / relative
        if not os.path.lexists(target):
            continue
        if (
            not _below_real_directories(native_root, relative)
            or _digest_on_disk(target) != previous[relative]
        ):
            kept.append(relative)
            continue
        try:
            target.unlink()
        except OSError as error:
            raise CodexAgentHomeError(
                f"cannot remove Codex home file {relative}: {error}"
            ) from error
    written = {relative: _digest(body) for relative, body in sorted(files.items())}
    if written != previous:
        body = json.dumps({"schemaVersion": _RECORD_SCHEMA, "files": written}, sort_keys=True)
        try:
            write_private_file_atomic(record, body.encode())
        except (OSError, PrivateAccessUnsupported) as error:
            raise CodexAgentHomeError(
                f"cannot record the Codex home files: {error}"
            ) from error
    for relative, body in sorted(files.items()):
        _write(native_root, relative, body)
    return tuple(kept)
