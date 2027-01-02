"""Verify publisher attestations independently of member consent and connector sessions."""

from __future__ import annotations

from base64 import b64decode, b64encode
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import sqlite3
from time import time_ns
from types import MappingProxyType
from typing import Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from mobe.core.runtime.harness import external_protocol as protocol
from mobe.kernel import inspect_private_file


@dataclass(frozen=True, slots=True)
class Publisher:
    """A reviewed signing key and its precise release and withdrawal scope."""

    key: bytes
    host: tuple[str, str]
    plugin: tuple[str, str]
    releases: frozenset[tuple[str, str, str, str]]
    max_age_ms: int = 86_400_000
    can_revoke: bool = True


PUBLISHERS: Mapping[tuple[str, str], Publisher] = MappingProxyType({})
PURPOSE = "mobe.external.installation.v1"
MAX_NUMBER = 2**53 - 1
_LABELS = ("signer", "keyId", "host", "issuer", "account", "device")
_FIELDS = frozenset(
    (
        *_LABELS,
        "publicKey",
        "purpose",
        "protocol",
        "state",
        "sequence",
        "hostRelease",
        "pluginRelease",
        "issuedAtMs",
        "expiresAtMs",
    )
)


def now_ms() -> int:
    return time_ns() // 1_000_000


def _decode(value: str, size: int) -> bytes:
    if type(value) is not str or len(value) != (size + 2) // 3 * 4:
        raise ValueError("Invalid encoding")
    raw = b64decode(value, validate=True)
    if len(raw) != size or b64encode(raw).decode("ascii") != value:
        raise ValueError("Noncanonical encoding")
    return raw


def _release(row: dict) -> tuple[str, str, str, str]:
    names = ("publisher", "package", "version", "digest")
    if (
        type(row) is not dict
        or row.keys() != set(names)
        or not all(protocol.reference(row[k]) for k in names)
        or not re.fullmatch("[0-9a-f]{64}", row["digest"])
    ):
        raise ValueError("Invalid release")
    return row["publisher"], row["package"], row["version"], row["digest"]


@dataclass(frozen=True, slots=True)
class Installation:
    key: bytes
    generation: int


@dataclass(frozen=True, slots=True)
class _Evidence:
    statement: dict
    wire: bytes
    signature: str
    key: bytes
    publisher: Publisher

    @property
    def digest(self):
        return sha256(self.wire).hexdigest()

    @property
    def identity(self):
        return (self.statement["signer"], self.key, self.publisher.host, self.publisher.plugin)

    @property
    def release(self):
        return self.statement["hostRelease"], self.statement["pluginRelease"]

    def usable(self, now: int) -> bool:
        s = self.statement
        host, plugin = self.release
        pair = (host["version"], host["digest"], plugin["version"], plugin["digest"])
        return (
            s["state"] == "active"
            and s["issuedAtMs"] <= now < s["expiresAtMs"]
            and s["expiresAtMs"] - s["issuedAtMs"] <= self.publisher.max_age_ms
            and pair in self.publisher.releases
        )

    def receipt(self):
        s = self.statement
        return {
            "ok": True,
            "host": s["host"],
            "fingerprint": sha256(self.key).hexdigest(),
            "sequence": s["sequence"],
            "expiresAtMs": s["expiresAtMs"],
            "state": s["state"],
        }


def _verify(statement: dict, signature: str, principal, *, historical_key: bytes | None = None) -> _Evidence:
    if type(statement) is not dict or statement.keys() != _FIELDS:
        raise ValueError("Invalid installation fields")
    s = statement
    if (
        s["purpose"] != PURPOSE
        or s["protocol"] != protocol.PROTOCOL
        or s["state"] not in ("active", "revoked")
        or not all(protocol.reference(s[k]) for k in _LABELS)
        or not all(
            type(s[k]) is int and 0 <= s[k] <= MAX_NUMBER for k in ("sequence", "issuedAtMs", "expiresAtMs")
        )
        or not s["sequence"]
        or s["issuedAtMs"] >= s["expiresAtMs"]
    ):
        raise ValueError("Invalid installation declaration")
    host = _release(s["hostRelease"])
    plugin = _release(s["pluginRelease"])
    key = _decode(s["publicKey"], 32)
    proof = _decode(signature, 64)
    publisher = PUBLISHERS.get((s["signer"], s["keyId"]))
    if historical_key is not None and (not publisher or publisher.key != historical_key):
        publisher = Publisher(historical_key, host[:2], plugin[:2], frozenset())
    if (
        not publisher
        or host[:2] != publisher.host
        or plugin[:2] != publisher.plugin
        or (s["issuer"], s["account"], s["device"]) != principal[:3]
        or (s["state"] == "revoked" and not publisher.can_revoke)
    ):
        raise PermissionError("Unapproved installation")
    wire = protocol.wire_bytes(s)
    try:
        Ed25519PublicKey.from_public_bytes(publisher.key).verify(proof, wire)
    except InvalidSignature as error:
        raise PermissionError("Unverified installation") from error
    return _Evidence(s, wire, signature, key, publisher)


@dataclass(frozen=True, slots=True)
class _Stored:
    evidence: _Evidence
    generation: int
    recorded: int
    highest: int


def _replacement(prior: _Stored | None, entry: _Evidence, now: int, rollback: int) -> _Stored | None:
    """A denial preserves the clock observation and leaves the installation untouched."""
    s = entry.statement
    revoked = s["state"] == "revoked"
    if s["issuedAtMs"] > now or (not revoked and (not entry.usable(now) or s["issuedAtMs"] <= rollback)):
        return None
    sequence = s["sequence"]
    if prior is None:
        return _Stored(entry, sequence, now, sequence)
    old = prior.evidence
    if entry.identity != old.identity or (not revoked and prior.recorded > now):
        return None
    if entry.digest == old.digest:
        return prior
    withdrawn = old.statement["state"] == "revoked"
    if (withdrawn and not revoked) or (sequence <= prior.highest and (withdrawn or not revoked)):
        return None
    continuous = (
        not revoked and old.release == entry.release and old.usable(now) and old.statement["issuedAtMs"] > rollback
    )
    return _Stored(entry, prior.generation if continuous else sequence, now, max(sequence, prior.highest))


class Installations:
    """One daemon's verified installation ledger. Only signed revocations can permanently disable a host."""

    def __init__(self, app):
        self.app = app
        self.path = app.state_dir / "external-installations.sqlite3"

    def _principal(self):
        bound = self.app._bound_grantor(self.app.owner)
        if not bound or type(bound[2]) is not int or bound[2] < 1:
            raise PermissionError("No current login")
        return bound[0], bound[1], self.app.node_id, bound[2]

    @staticmethod
    def _clock(db):
        row = db.execute("SELECT observed, invalid_through FROM installation_clock WHERE id=1").fetchone()
        if row is None:
            raise PermissionError("Missing installation clock")
        observed, invalid_through = row
        if type(observed) is not int or type(invalid_through) is not int or not -1 <= invalid_through <= observed:
            raise PermissionError("Invalid installation clock")
        return observed, invalid_through

    @staticmethod
    def _save_clock(db, observed, invalid_through):
        update = db.execute("UPDATE installation_clock SET observed=?, invalid_through=? WHERE id=1",
                            (observed, invalid_through))
        if update.rowcount != 1:
            raise sqlite3.OperationalError("Cannot record installation clock")

    @classmethod
    def _time(cls, db):
        observed, invalid_through = cls._clock(db)
        now = now_ms()
        if now < observed:
            invalid_through = observed
        if now != observed:
            cls._save_clock(db, max(now, observed), invalid_through)
        return now, invalid_through

    @classmethod
    def _declaration_time(cls, db):
        """Keep the final lock across commits. WAL needs exclusive mode on entry.

        With a rollback journal, wait for the current writer before retaining any read lock.
        """
        cls._time(db)
        wal = db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        db.commit()
        if not wal:
            db.execute("BEGIN EXCLUSIVE")
        if db.execute("PRAGMA locking_mode=EXCLUSIVE").fetchone()[0] != "exclusive":
            raise sqlite3.OperationalError("Cannot retain installation lock")
        if wal:
            db.execute("BEGIN EXCLUSIVE")
        observation = cls._time(db)
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        return observation

    @contextmanager
    def _db(self, *, create=False):
        if create:
            try:
                self.path.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass
        inspect_private_file(self.path)
        uri = self.path.absolute().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            if create:
                db.execute("""CREATE TABLE IF NOT EXISTS installations (
                    host TEXT PRIMARY KEY, statement BLOB NOT NULL, signature TEXT NOT NULL,
                    digest TEXT NOT NULL, generation INTEGER NOT NULL, recorded INTEGER NOT NULL,
                    highest INTEGER NOT NULL, signing_key BLOB
                ) WITHOUT ROWID""")
                if not db.execute("PRAGMA user_version").fetchone()[0]:
                    db.execute("""CREATE TABLE installation_clock (
                        id INTEGER PRIMARY KEY CHECK (id=1), observed INTEGER NOT NULL, invalid_through INTEGER NOT NULL
                    )""")
                    db.execute("""INSERT INTO installation_clock
                        SELECT 1, COALESCE(MAX(recorded), 0), COALESCE(MAX(recorded), -1) FROM installations""")
                    db.execute("PRAGMA user_version=1")
            if "signing_key" not in {r[1] for r in db.execute("PRAGMA table_info(installations)")}:
                db.execute("ALTER TABLE installations ADD COLUMN signing_key BLOB")
            yield db

    def _read(self, db, host, principal, *, history=False):
        row = db.execute("SELECT * FROM installations WHERE host=?", (host,)).fetchone()
        if row is None:
            return None
        key = row["signing_key"]
        evidence = _verify(json.loads(row["statement"]), row["signature"], principal,
                           historical_key=key if history else None)
        if (
            evidence.statement["host"] != host
            or (key is not None and evidence.publisher.key != key)
            or row["digest"] != evidence.digest
            or row["statement"] != evidence.wire
            or not 0 < row["generation"] <= evidence.statement["sequence"] <= row["highest"]
            or (evidence.statement["state"] == "active" and evidence.statement["sequence"] != row["highest"])
        ):
            raise PermissionError("Invalid installation record")
        if key is None:
            db.execute("UPDATE installations SET signing_key=? WHERE host=?", (evidence.publisher.key, host))
        return _Stored(evidence, row["generation"], row["recorded"], row["highest"])

    def resolve(self, host: str) -> Installation | None:
        if not PUBLISHERS or not self.path.exists():
            return None
        principal = self._principal()
        with self._db() as db:
            current = self._read(db, host, principal)
            if current is None:
                return None
            now, rollback = self._time(db)
        entry = current.evidence
        if (
            current.recorded > now
            or entry.statement["issuedAtMs"] <= rollback
            or not entry.usable(now)
            or self._principal() != principal
        ):
            return None
        return Installation(entry.key, current.generation)

    def accept(self, params: dict):
        if params.keys() != {"statement", "signature"}:
            raise ValueError("Invalid evidence envelope")
        principal = self._principal()
        entry = _verify(params["statement"], params["signature"], principal)
        s = entry.statement
        revoked = s["state"] == "revoked"
        if not self.path.exists():
            now = now_ms()
            if s["issuedAtMs"] > now or (not revoked and not entry.usable(now)):
                raise PermissionError("Expired or unapproved release")
        with self._db(create=True) as db:
            now, rollback = self._declaration_time(db)
            prior = self._read(db, s["host"], principal, history=True)
            record = _replacement(prior, entry, now, rollback)
            if self._principal() != principal:
                raise PermissionError("Login changed")
            if record is not None and record is not prior:
                written = db.execute(
                    "INSERT OR REPLACE INTO installations "
                    "(host, statement, signature, digest, generation, recorded, highest, signing_key) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (s["host"], entry.wire, entry.signature, entry.digest, record.generation, now, record.highest,
                     entry.publisher.key),
                )
                if written.rowcount != 1:
                    raise sqlite3.OperationalError("Cannot store installation declaration")
        if record is None:
            raise PermissionError("Expired or superseded installation")
        if prior and record is not prior and s["sequence"] <= prior.highest:
            raise PermissionError("Conflicting signed withdrawal")
        return entry.receipt()
