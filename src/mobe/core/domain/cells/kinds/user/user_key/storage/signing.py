# - One row per key. ``is_current`` marks the key in use; a key set aside when the
#   device moved keeps its private half in the same row, dated ``set_aside_on``.
#   Thirty days later, or as the fourth such key, the private half is cleared.
#   Rows are never deleted: they prove that this home had a key.
# - A revocation is recorded by key ID, also for a key this database does not
#   hold: an older copy found later must not bring the key back. A retired record
#   in an older file is such a revocation too, however late it can be read.
# - Moving older files never overwrites what a row says. It only adds a missing
#   row, a private half that an earlier, incomplete move could not read, or the
#   later date of a copy that is still valid.
# - Whether an older file may go is decided by what that file says, never by what
#   was written: a wrong row would otherwise confirm itself on the next attempt.
#   The machine may differ only where a fallback fingerprint was replaced since.
"""Signing key rows inside one open transaction."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, timedelta
from typing import TYPE_CHECKING

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.kernel import machine_fallback_fingerprint
from ..crypto import decode, key_id
from ..models import Damaged, Record

if TYPE_CHECKING:
    from .legacy import Found

SAVED_DAYS = 30
SAVED_LIMIT = 3
_STATES = frozenset({"unbound", "bound", "quarantined", "retired"})
_COLUMNS = ("owner, subject, device_uid, machine_fingerprint, key_id, public_key, private_key, "
            "created_at, state")


def checked_record(record: Record) -> Record:
    """Return ``record`` when its fields and key pair belong together."""
    try:
        if record.state not in _STATES or any(not isinstance(value, str) or not value for value in (
            record.owner, record.subject, record.device_uid, record.machine_fingerprint,
            record.key_id, record.public_key, record.created_at,
        )):
            raise ValueError
        public = decode(record.public_key, 32)
        if record.key_id != key_id(public):
            raise ValueError
        if record.private_key is not None:
            private = Ed25519PrivateKey.from_private_bytes(decode(record.private_key, 32))
            if private.public_key().public_bytes_raw() != public:
                raise ValueError
        elif record.state not in {"retired", "quarantined"}:
            raise ValueError
    except (RuntimeError, ValueError, TypeError):
        raise Damaged from None
    return record


def _fresh(day: date, today: date) -> bool:
    return 0 <= (today - day).days <= SAVED_DAYS


class SigningRows:
    def __init__(self, connection: sqlite3.Connection, owner: str) -> None:
        self._connection = connection
        self._owner = owner

    def known(self) -> bool:
        """Whether this account has any row, in whatever state."""
        return self._connection.execute(
            "SELECT 1 FROM signing_keys WHERE owner = ? LIMIT 1", (self._owner,)).fetchone() is not None

    def current(self) -> Record | None:
        return self._one("is_current = 1")

    def get(self, key_id: str) -> Record | None:
        return self._one("key_id = ?", key_id)

    def _one(self, condition: str, *values: str) -> Record | None:
        row = self._connection.execute(
            f"SELECT {_COLUMNS} FROM signing_keys WHERE owner = ? AND {condition}",
            (self._owner, *values)).fetchone()
        return None if row is None else checked_record(Record(*row))

    def saved(self) -> list[Record]:
        """Keys set aside with their private half, oldest first."""
        return [checked_record(Record(*row)) for row in self._connection.execute(
            f"SELECT {_COLUMNS} FROM signing_keys WHERE owner = ? AND is_current = 0 "
            "AND private_key IS NOT NULL AND state = 'quarantined' "
            "ORDER BY set_aside_on, created_at, key_id", (self._owner,))]

    def install(self, record: Record) -> None:
        """Make ``record`` the current key; the previous one was set aside before."""
        self._insert(record, current=True, set_aside_on=None)

    def update(self, record: Record) -> None:
        self._connection.execute(
            "UPDATE signing_keys SET machine_fingerprint = ?, state = ?, private_key = ? "
            "WHERE owner = ? AND key_id = ?",
            (record.machine_fingerprint, record.state, record.private_key, self._owner, record.key_id))

    def set_aside(self, record: Record, today: date) -> None:
        self._connection.execute(
            "UPDATE signing_keys SET is_current = 0, "
            "set_aside_on = CASE WHEN private_key IS NULL THEN NULL ELSE COALESCE(set_aside_on, ?) END "
            "WHERE owner = ? AND key_id = ?", (today.isoformat(), self._owner, record.key_id))

    def revoked(self) -> frozenset[str]:
        return frozenset(row[0] for row in self._connection.execute("SELECT key_id FROM revoked_signing_keys"))

    def revoke(self, key_ids: Iterable[str]) -> None:
        """Record revocations and clear the private half of every matching key."""
        self._connection.executemany(
            "INSERT OR IGNORE INTO revoked_signing_keys (key_id) VALUES (?)", [(key,) for key in key_ids])
        self._connection.execute(
            "UPDATE signing_keys SET state = 'retired', private_key = NULL, set_aside_on = NULL "
            "WHERE state <> 'retired' AND key_id IN (SELECT key_id FROM revoked_signing_keys)")

    def prune(self, today: date, *, reserved: str | None = None, count: bool = True) -> None:
        """Clear private halves past their date and, with ``count``, beyond the limit."""
        self._connection.execute(
            "UPDATE signing_keys SET private_key = NULL, set_aside_on = NULL "
            "WHERE owner = ? AND set_aside_on IS NOT NULL AND (set_aside_on < ? OR set_aside_on > ?)",
            (self._owner, (today - timedelta(days=SAVED_DAYS)).isoformat(), today.isoformat()))
        if not count:
            return
        keys = [row[0] for row in self._connection.execute(
            "SELECT key_id FROM signing_keys WHERE owner = ? AND set_aside_on IS NOT NULL "
            "ORDER BY set_aside_on, created_at, key_id", (self._owner,))]
        others = [key for key in keys if key != reserved]
        excess = others[:max(0, len(others) - SAVED_LIMIT + int(reserved in keys))]
        self._connection.executemany(
            "UPDATE signing_keys SET private_key = NULL, set_aside_on = NULL WHERE owner = ? AND key_id = ?",
            [(self._owner, key) for key in excess])

    def adopt(self, found: Found, today: date) -> None:
        """Add what older files hold."""
        self.revoke(record.key_id for record in (found.current, *found.archived)
                    if record is not None and record.state == "retired")
        revoked = self.revoked()
        if found.current is not None:
            self._adopt(found.current, revoked, today, current=True)
        for day, record in sorted(found.copies, key=lambda item: (item[0], item[1].created_at)):
            self._adopt(record if _fresh(day, today) else replace(record, private_key=None), revoked, today, day=day)
        for record in found.archived:
            self._adopt(record, revoked, today)

    def holds(self, found: Found, today: date) -> bool:
        """Whether every record read from an older file is in the database as that file has it."""
        revoked = self.revoked()

        def held(record: Record, *, needed: bool = True) -> bool:
            row = self.get(record.key_id)
            if row is None or (row.subject, row.device_uid, row.public_key, row.created_at) != (
                    record.subject, record.device_uid, record.public_key, record.created_at):
                return False
            if row.machine_fingerprint != record.machine_fingerprint != machine_fallback_fingerprint():
                return False
            if row.private_key is None:
                return record.private_key is None or not needed or record.key_id in revoked
            return record.private_key in (None, row.private_key)

        return (all(held(record) for record in (found.current, *found.archived) if record is not None)
                and all(held(record, needed=_fresh(day, today)) for day, record in found.copies))

    def _adopt(self, record: Record, revoked: frozenset[str], today: date, *,
               current: bool = False, day: date | None = None) -> None:
        if record.key_id in revoked or record.state == "retired":
            record, day = replace(record, state="retired", private_key=None), None
        row = self.get(record.key_id)
        if row is None:
            if current and self.current() is not None:
                current = False
                if record.state != "retired":
                    record = replace(record, state="quarantined")
            if not current and record.private_key is not None:
                day = day or today
            self._insert(record, current=current,
                         set_aside_on=day if record.private_key is not None else None)
        elif (row.state == "quarantined" and record.private_key is not None
              and (row.private_key is None or day is not None)):
            until = (day or today).isoformat()
            self._connection.execute(
                "UPDATE signing_keys SET private_key = ?, set_aside_on = ? WHERE owner = ? AND key_id = ? "
                "AND (private_key IS NULL OR set_aside_on < ? OR set_aside_on > ?)",
                (record.private_key, until, self._owner, record.key_id, until, today.isoformat()))

    def _insert(self, record: Record, *, current: bool, set_aside_on: date | None) -> None:
        self._connection.execute(
            f"INSERT INTO signing_keys ({_COLUMNS}, is_current, set_aside_on) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (owner, key_id) DO UPDATE SET subject = excluded.subject, "
            "device_uid = excluded.device_uid, machine_fingerprint = excluded.machine_fingerprint, "
            "private_key = excluded.private_key, state = excluded.state, "
            "is_current = excluded.is_current, set_aside_on = excluded.set_aside_on",
            (record.owner, record.subject, record.device_uid, record.machine_fingerprint, record.key_id,
             record.public_key, record.private_key, record.created_at, record.state, int(current),
             None if set_aside_on is None else set_aside_on.isoformat()))
