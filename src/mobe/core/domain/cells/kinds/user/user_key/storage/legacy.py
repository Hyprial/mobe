# - Before #1732 a signing key was a file with its own lock, archive and recovery
#   copies. These files are only read here and removed after their content was
#   read back from the database. Nothing writes them any more.
# - ``quarantine/`` proves that this home had a key, even when nothing in it can
#   be read, so whatever is not moved stays in place.
# - Only a file whose content the database holds is removed, and only while it still
#   has that content: an earlier version may write a new key to the same path. Any
#   other file stays: a copy of an account that shares the directory name, a damaged
#   one, a link, one that may not be read. The recorded revocation blocks a revoked
#   key whether or not its copy is still there; so a copy named after a revoked key
#   that may not be read holds up no replacement.
# - A file that is kept for good is named in the log only while something is moved
#   or no key is stored yet; otherwise every start would repeat it.
# - Another process may move the same files meanwhile. A file that is gone is not a
#   fault: its content was in the database before it went.
"""Signing key files written by earlier versions."""
from __future__ import annotations

import json
import logging
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from mobe.kernel import (
    fsync_directory,
    ipc_errors,
    PrivateAccessUnsupported,
    read_private_file,
    secure_private_directory,
)
from ..models import AccessRefused, Error, Record, StorageFault
from .signing import checked_record

_LOG = logging.getLogger(__name__)
_MAX_RECORD_BYTES = 16384
_FIELDS = frozenset({"schemaVersion", "algorithm", "keyId", "publicKey", "privateKey", "owner",
                     "subject", "deviceUid", "machineFingerprint", "createdAt", "state"})


def unique_fields(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


def remove_unchanged(path: Path, content: bytes) -> None:
    """Remove the file unless something else was written there since ``content`` was read."""
    try:
        if read_private_file(path, max_bytes=_MAX_RECORD_BYTES)[0] == content:
            path.unlink(missing_ok=True)
            fsync_directory(path.parent)
    except FileNotFoundError:
        pass


@contextmanager
def private_directories(root: Path) -> Iterator[None]:
    """Check the four directories down to ``root``, then sanitize errors of the reads inside."""
    try:
        secure_private_directory(root.parents[2], mode=None)
        for path in (root.parents[1], root.parent, root):
            secure_private_directory(path)
        yield
    except Error:
        raise
    except OSError:
        raise StorageFault from None
    except (RuntimeError, ValueError):
        raise Error(ipc_errors.USER_KEY_QUARANTINED) from None


@dataclass
class Found:
    current: Record | None = None
    copies: list[tuple[date, Record]] = field(default_factory=list)
    archived: list[Record] = field(default_factory=list)
    moved: dict[Path, bytes] = field(default_factory=dict, repr=False)
    unread: bool = False
    ignored: bool = False


class LegacySigningFiles:
    def __init__(self, root: Path, owner: str) -> None:
        self.owner = owner
        self.root = root
        self.current = root / "key.json"
        self.quarantine = root / "quarantine"
        self.recovery = self.quarantine / "recovery"

    def has_current(self) -> bool:
        try:
            self.current.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            raise StorageFault from None
        return True

    def has_quarantine(self) -> bool:
        try:
            with os.scandir(self.quarantine) as entries:
                return any(entries)
        except FileNotFoundError:
            return False
        except OSError:
            raise StorageFault from None

    def read_current(self) -> Record | None:
        """The current record; ``None`` when there is no file, also when it went just now."""
        with private_directories(self.root):
            try:
                return self._read(self.current)[0]
            except FileNotFoundError:
                return None

    def collect(self, *, copies: bool, revoked: frozenset[str]) -> Found:
        found = Found()
        if self.has_current():
            with private_directories(self.root), suppress(FileNotFoundError):
                found.current, found.moved[self.current] = self._read(self.current)
        if copies and self.has_quarantine():
            try:
                with private_directories(self.root), suppress(FileNotFoundError):
                    secure_private_directory(self.quarantine)
                    self._collect_archived(found)
                    secure_private_directory(self.recovery)
                    self._collect_copies(found, revoked)
            except Error:
                found.unread = True
                _LOG.warning("user key recovery copies could not be read; they are kept")
        return found

    def remove(self, found: Found) -> None:
        """Remove what the database now holds; a file that stays is tried again next time."""
        for path, content in found.moved.items():
            try:
                remove_unchanged(path, content)
            except (OSError, RuntimeError):
                _LOG.warning("user key recovery cleanup failed")
        for directory in (self.recovery, self.quarantine):
            try:
                directory.rmdir()
            except OSError:
                pass

    def _read(self, path: Path) -> tuple[Record, bytes]:
        try:
            raw, _ = read_private_file(path, max_bytes=_MAX_RECORD_BYTES)
        except PrivateAccessUnsupported:
            raise AccessRefused from None
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
            if (not isinstance(value, dict) or set(value) not in (_FIELDS, _FIELDS - {"privateKey"})
                    or type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1
                    or value["algorithm"] != "Ed25519" or value["owner"] != self.owner):
                raise ValueError
            return checked_record(Record(
                value["owner"], value["subject"], value["deviceUid"], value["machineFingerprint"],
                value["keyId"], value["publicKey"], value.get("privateKey"), value["createdAt"], value["state"],
            )), raw
        except (RuntimeError, ValueError, TypeError, KeyError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None

    def _collect_archived(self, found: Found) -> None:
        for path in self.quarantine.glob("*.json"):
            try:
                record, raw = self._read(path)
            except FileNotFoundError:
                continue
            except (Error, OSError):
                found.ignored = True
                continue
            if record.private_key is None:
                found.archived.append(record)
                found.moved[path] = raw

    def _collect_copies(self, found: Found, revoked: frozenset[str]) -> None:
        for path in self.recovery.iterdir():
            try:
                stamp = date.fromisoformat(path.name[:8])
                record, raw = self._read(path)
                if record.state != "quarantined" or path.name != f"{stamp:%Y%m%d}-{_filename(record.key_id)}":
                    raise ValueError
            except AccessRefused:
                self._sort_refused(path, revoked, found)
            except (Error, ValueError):
                found.ignored = True
            except FileNotFoundError:
                continue
            except (OSError, RuntimeError):
                found.unread = True
                _LOG.warning("user key recovery copy could not be read; it is kept and tried again")
            else:
                found.copies.append((stamp, record))
                found.moved[path] = raw

    @staticmethod
    def _sort_refused(path: Path, revoked: frozenset[str], found: Found) -> None:
        if path.name.partition("-")[2] in {_filename(key) for key in revoked}:
            found.ignored = True
            return
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        except OSError:
            found.unread = True
            _LOG.warning("user key recovery copy could not be read; it is kept and tried again")
            return
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_RECORD_BYTES:
            found.ignored = True
            return
        found.unread = True
        _LOG.warning(
            "user key recovery copy kept but not used: its access is not private; in the "
            "quarantine/recovery directory of this user key, let only your own account read "
            "the files, then log in again"
        )


def _filename(key_id: str) -> str:
    return key_id.replace(":", "-", 1) + ".json"
