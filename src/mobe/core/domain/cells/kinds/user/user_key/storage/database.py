# - One private SQLite file holds this device's signing and encryption keys
#   (#1732). SQLite supplies locking, atomic writes and crash recovery; who may
#   read the file is still decided by the shared private-path helpers.
# - An existing file is opened, never initialized. An empty or truncated file is
#   a valid empty database for SQLite, and "no table yet" would then read as "this
#   device never had a key". A new file is built in memory and published whole;
#   any other file without this schema is refused and left as it is.
# - Every operation starts with BEGIN IMMEDIATE, reads too: reading a record may
#   change it, and a transaction that turns from reader into writer fails at once
#   instead of waiting. Timeouts therefore bound the wait of every operation.
# - A refusal raised inside a transaction commits it: "this record is now
#   quarantined" must outlive the refusal it leads to. ``Damaged``, any other
#   exception, and a failed commit leave the database as it was.
# - The layout is compared with the full schema, not only the version number: a
#   missing revocation table would let a revoked key come back. Tables SQLite keeps
#   for itself, such as its statistics, are not part of it.
# - No WAL: a ``-wal`` file beside the database would keep private keys around. A
#   rollback journal holds old pages, so it must be as private as the database. A
#   journal without its database proves that there was one: nothing is created.
# - The database file is only inspected with ``lstat``. Opening and closing it
#   with another handle in this process would drop SQLite's POSIX locks.
"""Open, create and lock the private key database."""
from __future__ import annotations

import logging
import os
import sqlite3
import stat
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path

from mobe.kernel import (
    ipc_errors,
    mkdir_private_directory,
    private_access_supported,
    private_metadata_violation,
    PrivateAccessUnsupported,
    secure_private_directory,
    write_private_file_atomic,
)
from ..models import Busy, Damaged, Error, StorageFault

_LOG = logging.getLogger(__name__)
_APPLICATION_ID = 0x6D6F6B79
_VERSION = 1
_SIDE_FILES = ("-journal", "-wal", "-shm")
_BUSY = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})
_SYSTEM = frozenset({
    sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR,
    sqlite3.SQLITE_NOMEM, sqlite3.SQLITE_PERM, sqlite3.SQLITE_READONLY,
})
_SCHEMA = f"""
CREATE TABLE signing_keys (
  owner               TEXT    NOT NULL,
  key_id              TEXT    NOT NULL,
  public_key          TEXT    NOT NULL,
  private_key         TEXT,
  subject             TEXT    NOT NULL,
  device_uid          TEXT    NOT NULL,
  machine_fingerprint TEXT    NOT NULL,
  created_at          TEXT    NOT NULL,
  state               TEXT    NOT NULL CHECK (state IN ('unbound', 'bound', 'quarantined', 'retired')),
  is_current          INTEGER NOT NULL CHECK (is_current IN (0, 1)),
  set_aside_on        TEXT,
  PRIMARY KEY (owner, key_id),
  CHECK (state <> 'retired' OR private_key IS NULL)
);
CREATE UNIQUE INDEX one_current_signing_key ON signing_keys (owner) WHERE is_current = 1;
CREATE TABLE revoked_signing_keys (key_id TEXT PRIMARY KEY);
CREATE TABLE encryption_keys (
  locator             TEXT NOT NULL,
  key_id              TEXT NOT NULL,
  public_key          TEXT NOT NULL,
  private_key         TEXT,
  machine_fingerprint TEXT NOT NULL,
  created_at          TEXT NOT NULL,
  state               TEXT NOT NULL CHECK (state IN ('local', 'quarantined', 'revoked')),
  is_current          INTEGER NOT NULL CHECK (is_current IN (0, 1)),
  PRIMARY KEY (locator, key_id),
  CHECK ((state = 'revoked') = (private_key IS NULL))
);
CREATE UNIQUE INDEX one_current_encryption_key ON encryption_keys (locator) WHERE is_current = 1;
PRAGMA application_id = {_APPLICATION_ID};
PRAGMA user_version = {_VERSION};
"""


def _layout(connection: sqlite3.Connection) -> tuple:
    return (
        *(connection.execute(f"PRAGMA {name}").fetchone()[0] for name in ("application_id", "user_version")),
        *connection.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE substr(name, 1, 7) <> 'sqlite_' ORDER BY type, name"),
    )


@lru_cache(maxsize=1)
def _new_database() -> tuple[bytes, tuple]:
    """An empty key database, and the layout every key database must have."""
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript(_SCHEMA)
        return connection.serialize(), _layout(connection)


class Deadline:
    """One caller's lock-wait budget, shared by the transactions it needs."""

    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def left(self) -> float:
        return max(0.0, self._end - time.monotonic())


def _refusal(error: sqlite3.Error) -> Error:
    code = (getattr(error, "sqlite_errorcode", None) or 0) & 0xFF
    if code in _BUSY:
        return Busy()
    if code in _SYSTEM:
        return StorageFault()
    _LOG.warning("user key database cannot be read; the file is kept and no key is created")
    return Error(ipc_errors.USER_KEY_QUARANTINED)


class KeyDatabase:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / "identity" / "keys.sqlite"

    def present(self) -> bool:
        """Whether anything occupies the database path, usable or not; raise when only its journal is left."""
        try:
            self.path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            if not any(self._beside(suffix).exists(follow_symlinks=False) for suffix in _SIDE_FILES):
                return False
            if not self.path.exists(follow_symlinks=False):
                _LOG.warning("user key database is gone but its journal is still there; no key is created")
                raise Error(ipc_errors.USER_KEY_QUARANTINED) from None
        except OSError:
            raise StorageFault from None
        return True

    @contextmanager
    def transaction(self, *, timeout: float, create: bool = False) -> Iterator[sqlite3.Connection]:
        """Hold the database for one operation; ``USER_KEY_ABSENT`` when there is none to open."""
        if not private_access_supported():
            raise Error(ipc_errors.USER_KEY_UNBOUND)
        try:
            self._prepare(create=create)
            with closing(sqlite3.connect(
                f"{self.path.as_uri()}?mode=rw", uri=True, timeout=timeout, isolation_level=None,
            )) as connection:
                connection.execute("PRAGMA secure_delete = ON")
                connection.execute("BEGIN IMMEDIATE")
                self._require_schema(connection)
                try:
                    yield connection
                except Damaged:
                    raise
                except Error:
                    connection.execute("COMMIT")
                    raise
                connection.execute("COMMIT")
        except sqlite3.Error as error:
            raise _refusal(error) from None

    def _prepare(self, *, create: bool) -> None:
        try:
            for path, mode in ((self.state_dir, None), (self.path.parent, 0o700)):
                try:
                    path.lstat()
                except FileNotFoundError:
                    if not create:
                        raise Error(ipc_errors.USER_KEY_ABSENT) from None
                    mkdir_private_directory(path, parents=path == self.state_dir, exist_ok=True)
                secure_private_directory(path, mode=mode)
            try:
                metadata = self.path.lstat()
            except FileNotFoundError:
                if not self.present():
                    if not create:
                        raise Error(ipc_errors.USER_KEY_ABSENT) from None
                    self._publish()
                metadata = self.path.lstat()
            self._check_private(self.path, metadata)
            self._check_side_files()
        except Error:
            raise
        except OSError:
            raise StorageFault from None
        except (RuntimeError, ValueError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None

    @staticmethod
    def _check_private(path: Path, metadata: os.stat_result) -> None:
        if (not stat.S_ISREG(metadata.st_mode)
                or private_metadata_violation(path, metadata, mode=0o600) is not None):
            raise PrivateAccessUnsupported("unsafe-file")

    def _beside(self, suffix: str) -> Path:
        return self.path.with_name(self.path.name + suffix)

    def _check_side_files(self) -> None:
        """Refuse files beside the database that may expose keys."""
        journal, *others = map(self._beside, _SIDE_FILES)
        if any(path.exists(follow_symlinks=False) for path in others):
            raise PrivateAccessUnsupported("unsafe-file")
        try:
            self._check_private(journal, journal.lstat())
        except FileNotFoundError:
            pass
        except OSError:
            if journal.exists(follow_symlinks=False):
                raise

    def _publish(self) -> None:
        try:
            write_private_file_atomic(self.path, _new_database()[0], exclusive=True, create_parent=False)
        except FileExistsError:
            pass

    @staticmethod
    def _require_schema(connection: sqlite3.Connection) -> None:
        if (_layout(connection) != _new_database()[1]
                or connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete"):
            raise sqlite3.DatabaseError("not a key database of this version")
