"""Look at, change and hold the key database, or lay down the files of earlier versions.

Tests that need to see a private half read it here, never through product code.
A test that hands a store to another process or thread uses ``held``: it takes the
same lock as the product, for as long as the block runs.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from mobe.kernel import identity_slug, write_private_file_atomic

SIGNING = ("owner", "subject", "device_uid", "machine_fingerprint", "key_id", "public_key", "private_key",
           "created_at", "state", "is_current", "set_aside_on")
NAMES = {"owner": "owner", "subject": "subject", "device_uid": "deviceUid",
         "machine_fingerprint": "machineFingerprint", "key_id": "keyId", "public_key": "publicKey",
         "private_key": "privateKey", "created_at": "createdAt", "state": "state"}


def hidden(value) -> str:
    """A fingerprint to compare in an assertion whose failure must not print a private key."""
    return hashlib.sha256(repr(value).encode()).hexdigest()


def database(state_dir: Path) -> Path:
    return Path(state_dir) / "identity" / "keys.sqlite"


@contextmanager
def connected(state_dir: Path) -> Iterator[sqlite3.Connection]:
    path = database(state_dir)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        with connection:
            yield connection


@contextmanager
def held(state_dir: Path) -> Iterator[None]:
    """Keep the existing database busy for every other connection."""
    path = database(state_dir)
    with closing(sqlite3.connect(
        f"{path.as_uri()}?mode=rw", uri=True, timeout=5, isolation_level=None, check_same_thread=False,
    )) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            connection.execute("ROLLBACK")


def signing_rows(state_dir: Path) -> list[dict]:
    """Every signing key row, oldest key first; empty without a database."""
    if not database(state_dir).exists():
        return []
    with connected(state_dir) as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM signing_keys ORDER BY created_at, key_id")]


def current_signing(state_dir: Path) -> dict | None:
    return next((row for row in signing_rows(state_dir) if row["is_current"]), None)


def signing_view(state_dir: Path) -> dict | None:
    """The current signing key without its private half, safe to show in a failing assertion."""
    row = current_signing(state_dir)
    return None if row is None else {name: value for name, value in row.items() if name != "private_key"}


def digest(state_dir: Path) -> str | None:
    """A printable fingerprint of what the database holds, or of its bytes when it cannot be read."""
    path = database(state_dir)
    if not path.exists():
        return None
    try:
        content = repr(snapshot(state_dir)).encode()
    except sqlite3.DatabaseError:
        content = path.read_bytes()
    return hashlib.sha256(content).hexdigest()


def drop_signing(state_dir: Path, key_id: str) -> None:
    """Remove one row, as if the record had been lost; the product never does this."""
    with connected(state_dir) as connection:
        removed = connection.execute("DELETE FROM signing_keys WHERE key_id = ?", (key_id,))
        assert removed.rowcount == 1


def drop_encryption(state_dir: Path, locator: str) -> int:
    """Remove the encryption key of one identity, if there is one; the product never does this."""
    if not database(state_dir).exists():
        return 0
    with connected(state_dir) as connection:
        return connection.execute("DELETE FROM encryption_keys WHERE locator = ?", (locator,)).rowcount


class Held:
    """``held`` for a test that takes and releases the database in separate steps."""

    def __init__(self, state_dir: Path) -> None:
        self._state = state_dir
        self._block = None

    def acquire(self, *_args) -> None:
        self._block = held(self._state)
        self._block.__enter__()

    def release(self) -> None:
        block, self._block = self._block, None
        if block is not None:
            block.__exit__(None, None, None)


def saved_signing(state_dir: Path) -> list[dict]:
    """Keys set aside that still hold their private half."""
    return [row for row in signing_rows(state_dir) if not row["is_current"] and row["private_key"]]


def change_signing(state_dir: Path, key_id: str, /, **fields) -> None:
    assert fields and set(fields) <= set(SIGNING)
    with connected(state_dir) as connection:
        changed = connection.execute(
            f"UPDATE signing_keys SET {', '.join(f'{name} = ?' for name in fields)} WHERE key_id = ?",
            (*fields.values(), key_id))
        assert changed.rowcount == 1


def revoked_signing(state_dir: Path) -> set[str]:
    with connected(state_dir) as connection:
        return {row[0] for row in connection.execute("SELECT key_id FROM revoked_signing_keys")}


def encryption_rows(state_dir: Path) -> list[dict]:
    if not database(state_dir).exists():
        return []
    with connected(state_dir) as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM encryption_keys ORDER BY created_at, key_id")]


def change_encryption(state_dir: Path, key_id: str, /, **fields) -> None:
    with connected(state_dir) as connection:
        changed = connection.execute(
            f"UPDATE encryption_keys SET {', '.join(f'{name} = ?' for name in fields)} WHERE key_id = ?",
            (*fields.values(), key_id))
        assert changed.rowcount == 1


def snapshot(state_dir: Path) -> tuple[list[dict], list[dict]]:
    """Everything both key tables hold, to assert that an operation changed nothing."""
    return tuple([{**row, "private_key": row["private_key"] and hidden(row["private_key"])} for row in rows]
                 for rows in (signing_rows(state_dir), encryption_rows(state_dir)))


class OldFiles:
    """The signing key files of one account as versions before the database wrote them."""

    def __init__(self, state_dir: Path, owner: str) -> None:
        self._state = Path(state_dir)
        self.root = self._state / "identity" / "user-keys" / identity_slug(owner)
        self.current = self.root / "key.json"
        self.quarantine = self.root / "quarantine"
        self.recovery = self.quarantine / "recovery"

    def write_current(self, row: dict, **changes) -> Path:
        return self._write(self.current, {**row, **changes})

    def write_copy(self, row: dict, *, age: int = 0, **changes) -> Path:
        name = f"{day(age):%Y%m%d}-{row['key_id'].replace(':', '-')}.json"
        return self._write(self.recovery / name, {**row, "state": "quarantined", **changes})

    def write_archive(self, row: dict, **changes) -> Path:
        name = row["key_id"].replace(":", "-") + ".json"
        return self._write(self.quarantine / name, {**row, "state": "quarantined", "private_key": None, **changes})

    def _write(self, path: Path, row: dict) -> Path:
        value = {name: row[column] for column, name in NAMES.items() if row[column] is not None}
        value.update(schemaVersion=1, algorithm="Ed25519")
        for directory in reversed([path.parent, *path.parent.parents]):
            if directory == self._state or self._state in directory.parents:
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private_file_atomic(path, json.dumps(value).encode(), create_parent=False)
        return path


class OldEncryptionFile:
    """The encryption key file of one identity as versions before the database wrote it."""

    def __init__(self, state_dir: Path, kind: str, subject: str | None, device_uid: str) -> None:
        self._state = Path(state_dir)
        self.identity = {"keyKind": kind, "subject": subject, "deviceUid": device_uid}
        locator = json.dumps([kind, subject, device_uid], separators=(",", ":")).encode()
        self.locator = hashlib.sha256(locator).hexdigest()
        self.root = self._state / "identity" / "encryption-keys" / self.locator
        self.current = self.root / "key.json"

    def row(self) -> dict:
        return next(row for row in encryption_rows(self._state) if row["locator"] == self.locator)

    def value(self) -> dict:
        row = self.row()
        value = {"schemaVersion": 1, "algorithm": "X25519", **self.identity,
                 "machineFingerprint": row["machine_fingerprint"], "keyId": row["key_id"],
                 "publicKey": row["public_key"], "createdAt": row["created_at"], "state": row["state"]}
        if row["private_key"] is not None:
            value["privateKey"] = row["private_key"]
        return value

    def write(self, value: dict) -> Path:
        return self.write_bytes(json.dumps(value).encode())

    def write_bytes(self, content: bytes) -> Path:
        for directory in reversed([self.root, *self.root.parents]):
            if directory == self._state or self._state in directory.parents:
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private_file_atomic(self.current, content, create_parent=False)
        return self.current


def day(age: int = 0) -> date:
    return datetime.now(UTC).date() - timedelta(days=age)


def forget_database(state_dir: Path) -> None:
    """Leave only what was written as files: the home of a version before the database."""
    database(state_dir).unlink()
