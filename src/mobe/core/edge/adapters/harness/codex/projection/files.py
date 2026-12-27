"""Writing mobe's own files into a Codex home, and nothing else.

Decision record (#2639, docs/design/hc-only-agents/design.md section 4.1):
- A file the config source names is always replaced as a whole. A link in its place
  is replaced, never written through. A linked parent folder is refused, because the
  file would land outside the Codex home, and so is a folder in the file's place. A
  link to a folder counts as a folder: replacing it would drop the ``sessions`` link
  when the source names a file ``sessions``.
- A file that left the source is deleted only when the record names it and its bytes
  are still those mobe wrote. Everything else stays; folders always stay. A recorded
  path that is now the same file as one the source names (a rename of case only on
  macOS or Windows) is neither deleted nor reported.
- A recorded path or a source name is used only when the platform's own path type
  reads it exactly as the POSIX path does, without a drive, root, ``.`` or ``..``;
  on Windows also without ``:`` (alternate streams) and without a part ending in a
  dot or a space, which Windows strips. One bad recorded path makes the whole record
  unusable; one bad source name refuses the start before anything changes.
- The record holds path and SHA-256 of the bytes written, which differ from the source
  for a custom model vendor. ``ConfigProjectionReceipt`` cannot carry that: it is
  rebuilt from the source at each start and never stored. The record lies beside the
  published revisions, outside CODEX_HOME, because older releases refuse to start when
  they find a file they do not know there.
- A missing or unreadable record means "mobe wrote nothing": files stay.
- Order: delete dropped files, write, record. A dropped entry leaves the record
  whether its file was deleted or kept. After a successful run the record names
  every file of the source, so a file that was already identical counts as mobe's:
  agents from before the record need this. After a failed delete or write it holds
  the earlier entries that still apply and the files this run actually wrote; an
  identical file found on the way is not claimed. A crash before the record leaves
  new files unrecorded, and they stay.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import stat
from collections.abc import Mapping
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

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


def portable_relative_name(name: str, flavour: type[PurePath] = PurePath) -> bool:
    """Whether *flavour* reads *name* as the same file below a folder as POSIX does."""

    posix = PurePosixPath(name)
    if not posix.parts or posix.as_posix() != name or ".." in posix.parts or "\0" in name:
        return False
    native = flavour(name)
    if posix.anchor or native.anchor or native.parts != posix.parts:
        return False
    return not isinstance(native, PureWindowsPath) or not any(
        ":" in part or part.endswith((".", " ")) for part in posix.parts
    )


def _same_entry(left: Path, right: Path) -> bool:
    try:
        return os.path.samestat(left.lstat(), right.lstat())
    except OSError:
        return False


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
        if not isinstance(digest, str) or not portable_relative_name(relative):
            return {}
    return files


def _write(native_root: Path, relative: str, body: bytes) -> bool:
    """Put *body* in place; False when the private file already held it."""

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
        return False
    try:
        write_private_file_atomic(target, body)
    except (OSError, PrivateAccessUnsupported) as error:
        raise CodexAgentHomeError(
            f"cannot write Codex home file {relative}: {error}"
        ) from error
    return True


def _save_record(record: Path, previous: dict[str, str], claims: dict[str, str]) -> None:
    if claims == previous:
        return
    body = json.dumps({"schemaVersion": _RECORD_SCHEMA, "files": claims}, sort_keys=True)
    try:
        write_private_file_atomic(record, body.encode())
    except (OSError, PrivateAccessUnsupported) as error:
        raise CodexAgentHomeError(f"cannot record the Codex home files: {error}") from error


def write_codex_files(
    native_root: Path, files: Mapping[str, bytes], *, record: Path
) -> tuple[str, ...]:
    """Make *files* mobe's files; return dropped ones kept because they changed."""

    for relative in sorted(files):
        if not portable_relative_name(relative):
            raise CodexAgentHomeError(
                f"cannot write Codex home file {relative!r}: this system would not read "
                "that name as a file of the Codex home; rename it in the config source"
            )
    previous = _read_record(record)
    claims = dict(previous)
    written: dict[str, str] = {}
    kept: list[str] = []
    try:
        for relative in sorted(previous.keys() - files.keys()):
            target = native_root / relative
            if any(_same_entry(target, native_root / name) for name in files):
                continue
            if os.path.lexists(target):
                if (
                    not _below_real_directories(native_root, relative)
                    or _digest_on_disk(target) != previous[relative]
                ):
                    kept.append(relative)
                else:
                    try:
                        target.unlink()
                    except OSError as error:
                        raise CodexAgentHomeError(
                            f"cannot remove Codex home file {relative}: {error}"
                        ) from error
            del claims[relative]
        for relative, body in sorted(files.items()):
            if _write(native_root, relative, body):
                written[relative] = _digest(body)
    except Exception:
        with contextlib.suppress(CodexAgentHomeError):
            _save_record(record, previous, {**claims, **written})
        raise
    _save_record(record, previous, {name: _digest(body) for name, body in files.items()})
    return tuple(kept)
