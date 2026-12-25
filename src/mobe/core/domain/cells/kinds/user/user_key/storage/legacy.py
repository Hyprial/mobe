# - Before #1732 a signing key was a file with its own lock, archive and recovery
#   copies. These files are only read here and removed after their content was
#   read back from the database. Nothing writes them any more.
# - ``quarantine/`` proves that this home had a key, even when nothing in it can
#   be read, so whatever is not moved stays in place.
# - A copy whose access is not private is kept and logged. A copy named after a
#   revoked key is removed unread: it holds that key or is invalid anyway. When it
#   cannot be removed, the revocation recorded in the database still blocks it.
"""Signing key files written by earlier versions."""
from __future__ import annotations

import json
import logging
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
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
    moved: list[Path] = field(default_factory=list)
    invalid: list[Path] = field(default_factory=list)
    unread: bool = False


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

    def read_current(self) -> Record:
        with private_directories(self.root):
            return self._read(self.current)

    def collect(self, *, copies: bool, revoked: frozenset[str]) -> Found:
        found = Found()
        if self.has_current():
            found.current = self.read_current()
            found.moved.append(self.current)
        if copies and self.has_quarantine():
            try:
                with private_directories(self.root):
                    secure_private_directory(self.quarantine)
                    self._collect_archived(found)
                    if self.recovery.exists(follow_symlinks=False):
                        secure_private_directory(self.recovery)
                        self._collect_copies(found, revoked)
            except Error:
                found.unread = True
                _LOG.warning("user key recovery copies could not be read; they are kept")
        return found

    def remove(self, found: Found) -> None:
        """Remove what the database now holds; a file that stays is tried again next time."""
        for path in (*found.moved, *found.invalid):
            try:
                path.unlink(missing_ok=True)
                fsync_directory(path.parent)
            except OSError:
                _LOG.warning("user key recovery cleanup failed")
        for directory in (self.recovery, self.quarantine):
            try:
                directory.rmdir()
            except OSError:
                pass

    def _read(self, path: Path) -> Record:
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
            ))
        except (RuntimeError, ValueError, TypeError, KeyError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None

    def _collect_archived(self, found: Found) -> None:
        for path in self.quarantine.glob("*.json"):
            try:
                record = self._read(path)
            except (Error, OSError):
                continue
            if record.private_key is None:
                found.archived.append(record)
                found.moved.append(path)

    def _collect_copies(self, found: Found, revoked: frozenset[str]) -> None:
        for path in self.recovery.iterdir():
            try:
                stamp = date.fromisoformat(path.name[:8])
                record = self._read(path)
                if record.state != "quarantined" or path.name != f"{stamp:%Y%m%d}-{_filename(record.key_id)}":
                    raise ValueError
            except AccessRefused:
                self._sort_refused(path, revoked, found)
            except (Error, ValueError):
                found.invalid.append(path)
            except (OSError, RuntimeError):
                found.unread = True
            else:
                found.copies.append((stamp, record))
                found.moved.append(path)

    @staticmethod
    def _sort_refused(path: Path, revoked: frozenset[str], found: Found) -> None:
        if path.name.partition("-")[2] in {_filename(key) for key in revoked}:
            found.invalid.append(path)
            return
        try:
            info = path.lstat()
        except OSError:
            found.unread = True
            return
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_RECORD_BYTES:
            found.invalid.append(path)
            return
        found.unread = True
        _LOG.warning(
            "user key recovery copy kept but not used: its access is not private; in the "
            "quarantine/recovery directory of this user key, let only your own account read "
            "the files, then log in again"
        )


def _filename(key_id: str) -> str:
    return key_id.replace(":", "-", 1) + ".json"
