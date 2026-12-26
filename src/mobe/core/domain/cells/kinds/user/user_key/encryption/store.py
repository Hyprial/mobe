"""Local-only encryption key custody, explicitly provisioned by a daemon caller.

No login/IPC hook activates this core. Identity inputs must eventually come from
trusted daemon/device context, not an agent request. Local records do not prove
OIDC identity or device ownership. Never replace a quarantined/revoked key
implicitly: replacement requires the future rewrap/read-back lifecycle.

The row locator is a digest of the structured identity, so neither the subject nor
the device uid is ever part of a path. Keys share the signing keys' database.

An identity has one current key and may have others: an earlier version, started
again after the move, made its own. Only the current one is published. A sealed
envelope is opened with whichever key it was sealed to.

The private half leaves the transaction before it is used. A revocation that commits
in between does not stop the operation already running.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from mobe.kernel import (
    ipc_errors,
    log_machine_identity_change,
    machine_fallback_fingerprint,
    MachineIdentity,
    read_private_file,
    warn_changed_fallback,
)
from ..crypto import decode
from ..models import Damaged, Error, StorageFault
from ..storage import Deadline, KeyDatabase, private_directories, remove_unchanged, unique_fields
from .crypto import exchange, generate, validate_pair
from .models import Record

_LOG = logging.getLogger(__name__)


def _sealed_to(envelope: dict) -> frozenset[str]:
    """The key IDs an unverified envelope names; they only choose among this device's keys."""
    try:
        return frozenset(row["recipientKeyId"] for row in envelope["recipients"])
    except (KeyError, TypeError):
        return frozenset()


class Store:
    def __init__(self, *, state_dir: Path, kind: str, subject: str | None,
                 device_uid: str, identity: MachineIdentity):
        def valid(value):
            return (isinstance(value, str) and bool(value) and len(value) <= 1024
                    and not any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value))

        if (kind not in ("user", "host") or not valid(device_uid)
                or (identity.fingerprint is not None and not valid(identity.fingerprint))
                or (kind == "user" and not valid(subject))
                or (kind == "host" and subject is not None)):
            raise Error(ipc_errors.PAYLOAD_INVALID)
        self.kind, self.subject = kind, subject
        self.device_uid = device_uid
        self.identity = identity
        self.fingerprint = identity.fingerprint
        self.identity_status = identity.status
        locator = json.dumps([kind, subject, device_uid], separators=(",", ":")).encode()
        self._locator = hashlib.sha256(locator).hexdigest()
        self._database = KeyDatabase(state_dir)
        self._file = Path(state_dir) / "identity" / "encryption-keys" / self._locator / "key.json"

    @contextmanager
    def _transaction(self, wait: Deadline, *, create: bool = False) -> Iterator[sqlite3.Connection]:
        """Move an older key file in, then hold the database; ``USER_KEY_ABSENT`` without one."""
        self._move_file(wait)
        with self._database.transaction(timeout=wait.left(), create=create) as connection:
            yield connection

    def _move_file(self, wait: Deadline) -> None:
        """Add an older file's key, and remove the file once the database answers with what it says."""
        try:
            self._file.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError:
            raise StorageFault from None
        with private_directories(self._file.parent):
            try:
                content = read_private_file(self._file, max_bytes=16384)[0]
                record = self._parse(content)
            except FileNotFoundError:
                return
        with self._database.transaction(timeout=wait.left(), create=True) as connection:
            if self._held(connection, record.key_id) is None or record.state == "revoked":
                self._write(connection, record)
        with self._database.transaction(timeout=wait.left()) as connection:
            held = self._held(connection, record.key_id)
            if (held is None or (held.public_key, held.created_at) != (record.public_key, record.created_at)
                    or held.fingerprint != record.fingerprint != machine_fallback_fingerprint()
                    or (held.state != "revoked" and held.private_key != record.private_key)):
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
        try:
            remove_unchanged(self._file, content)
        except (OSError, RuntimeError):
            _LOG.warning("user encryption key file could not be removed after it was moved")

    def _write(self, connection: sqlite3.Connection, record: Record) -> None:
        connection.execute(
            "INSERT INTO encryption_keys (locator, key_id, public_key, private_key, "
            "machine_fingerprint, created_at, state, is_current) VALUES (?, ?, ?, ?, ?, ?, ?, "
            "NOT EXISTS (SELECT 1 FROM encryption_keys WHERE locator = ? AND is_current = 1)) "
            "ON CONFLICT (locator, key_id) DO UPDATE SET private_key = excluded.private_key, "
            "machine_fingerprint = excluded.machine_fingerprint, state = excluded.state",
            (self._locator, record.key_id, record.public_key, record.private_key,
             record.fingerprint, record.created_at, record.state, self._locator))

    def _all(self, connection: sqlite3.Connection) -> list[Record]:
        """Every key of this identity, the current one first."""
        rows = connection.execute(
            "SELECT is_current, machine_fingerprint, key_id, public_key, private_key, created_at, state "
            "FROM encryption_keys WHERE locator = ? ORDER BY is_current DESC, created_at, key_id",
            (self._locator,)).fetchall()
        if rows and not rows[0][0]:
            raise Damaged
        records = [Record(self.kind, self.subject, self.device_uid, *row[1:]) for row in rows]
        try:
            for record in records:
                validate_pair(record.public_key, record.private_key, record.key_id)
        except (ValueError, TypeError):
            raise Damaged from None
        return records

    def _held(self, connection: sqlite3.Connection, key_id: str) -> Record | None:
        return next((record for record in self._all(connection) if record.key_id == key_id), None)

    def _parse(self, raw: bytes) -> Record:
        """One key file of an earlier version, with its full identity checked."""
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
            fields = {"schemaVersion", "algorithm", "keyKind", "subject", "deviceUid",
                      "machineFingerprint", "keyId", "publicKey", "privateKey", "createdAt", "state"}
            if (not isinstance(value, dict) or set(value) not in (fields, fields - {"privateKey"})
                    or type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1
                    or value["algorithm"] != "X25519" or value["keyKind"] != self.kind
                    or value["subject"] != self.subject or value["deviceUid"] != self.device_uid
                    or value["state"] not in ("local", "quarantined", "revoked")
                    or any(not isinstance(v, str) or not v for k, v in value.items()
                           if k not in {"schemaVersion", "subject"})):
                raise ValueError
            private = value.get("privateKey")
            if (value["state"] == "revoked") != (private is None):
                raise ValueError
            validate_pair(value["publicKey"], private, value["keyId"])
        except (ValueError, TypeError, KeyError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None
        return Record(self.kind, self.subject, self.device_uid, value["machineFingerprint"],
                      value["keyId"], value["publicKey"], private, value["createdAt"], value["state"])

    def _read(self, connection: sqlite3.Connection, key_ids: frozenset[str] = frozenset()) -> Record:
        """A key among ``key_ids``, a usable one first, else the current one, checked against this machine."""
        records = self._all(connection)
        if not records:
            raise Error(ipc_errors.USER_KEY_ABSENT)
        named = [found for found in records if found.key_id in key_ids]
        record = next(filter(self._usable_here, named), (named or records)[0])
        if self.fingerprint is None:
            return record
        if record.fingerprint != self.fingerprint and record.state == "local":
            if self.identity_status == "known" and record.fingerprint == machine_fallback_fingerprint():
                record = replace(record, fingerprint=self.fingerprint)
                self._write(connection, record)
                log_machine_identity_change("updated", "unknown", self.identity.source)
            elif self.identity_status == "absent":
                warn_changed_fallback()
            else:
                record = replace(record, state="quarantined")
                self._write(connection, record)
                log_machine_identity_change("quarantined", "unknown", self.identity.source)
        return record

    def _usable_here(self, record: Record) -> bool:
        return record.state == "local" and (
            self.identity_status != "known"
            or record.fingerprint in (self.fingerprint, machine_fallback_fingerprint()))

    def _local(self, key_ids: frozenset[str] = frozenset(), *, lock_timeout: float = 15.0) -> Record:
        """A usable key of this device, one of ``key_ids`` if it has it; an existing one only."""
        with self._transaction(Deadline(lock_timeout)) as connection:
            record = self._read(connection, key_ids)
        self._require_local(record)
        return record

    @staticmethod
    def _require_local(record: Record) -> None:
        if record.state == "quarantined":
            raise Error(ipc_errors.USER_KEY_QUARANTINED)
        if record.state != "local" or record.private_key is None:
            raise Error(ipc_errors.USER_KEY_UNBOUND)

    def ensure(self, *, lock_timeout: float = 15.0) -> dict:
        """Idempotent explicit local provisioning, not trusted publication."""
        if self.fingerprint is None:
            raise Error(ipc_errors.USER_KEY_ABSENT)
        with self._transaction(Deadline(lock_timeout), create=True) as connection:
            if not self._all(connection):
                kid, public, private = generate()
                self._write(connection, Record(
                    self.kind, self.subject, self.device_uid, self.fingerprint,
                    kid, public, private, datetime.now(UTC).isoformat()))
            self._read(connection)
            for saved in self._all(connection):
                if (self.kind == "user" and self.identity_status == "known"
                    and saved.state == "quarantined" and saved.fingerprint == self.fingerprint):
                    self._write(connection, replace(saved, state="local"))
            record = self._all(connection)[0]
        self._require_local(record)
        return record.public()

    def status(self) -> dict:
        try:
            with self._transaction(Deadline(15.0)) as connection:
                return self._read(connection).public()
        except Error as error:
            if error.code != ipc_errors.USER_KEY_ABSENT:
                raise
            return {"algorithm": "X25519", "keyKind": self.kind,
                    "subject": self.subject, "deviceUid": self.device_uid,
                    "keyId": None, "publicKey": None, "state": "absent"}

    def exchange(self, peer_public_key: str, *, key_id: str) -> bytes:
        """Internal crypto operation only. No private-key export or IPC wrapper."""
        record = self._local(frozenset({key_id}))
        if key_id != record.key_id:
            raise Error(ipc_errors.USER_KEY_ABSENT)
        return exchange(record.private_key, peer_public_key)

    def _require_custody(self, owner_key=None, *, check_owner: bool = True) -> None:
        """Sealed custody is user-scoped: never a host key, never another sub's envelope."""
        if self.kind != "user" or (check_owner and getattr(owner_key, "owner", None) != self.subject):
            raise Error(ipc_errors.USER_KEY_UNBOUND)

    def recipient(self):
        """This device's public recipient; requires an active local key."""
        from mobe.identity import ProviderKeys
        self._require_custody(check_owner=False)
        record = self._local()
        return ProviderKeys.Recipient(record.key_id, decode(record.public_key, 32))

    def open_sealed(self, envelope: dict, *, owner_key) -> bytes:
        """Verify and open a sealed envelope with this device's key."""
        from mobe.identity import ProviderKeys
        self._require_custody(owner_key)
        record = self._local(_sealed_to(envelope))
        return ProviderKeys.open_envelope(envelope, owner_key=owner_key, recipient_key_id=record.key_id,
                                          private_key=decode(record.private_key, 32))

    def open_service_grant(
        self, envelope: dict, *, org: str, grant_id: str, grantor: str,
        service_device: str, port: int, recipient_owner: str, recipient_device: str,
        lock_timeout: float = 15.0,
    ) -> bytes:
        """Open a service-grant credential sealed to this device's key; no owner key is involved.

        The caller passes structured grant fields from the document it read; this
        store supplies its own encryptionKeyId and rebuilds the expected header via
        service_grant_header. An envelope whose own header differs is refused.
        Custody stays user-scoped.
        """
        from ........kernel.impl.sealed_envelope import open_service_grant
        self._require_custody(check_owner=False)
        record = self._local(_sealed_to(envelope), lock_timeout=lock_timeout)
        return open_service_grant(
            envelope, org=org, grant_id=grant_id, grantor=grantor,
            service_device=service_device, port=port,
            recipient_owner=recipient_owner, recipient_device=recipient_device,
            encryption_key_id=record.key_id, private_key=decode(record.private_key, 32),
        )

    def probe_sealed(self, envelope: dict, *, owner_key) -> bool:
        """Verify and unwrap this device's DEK without decrypting the payload; raise on any refusal."""
        from mobe.identity import ProviderKeys
        self._require_custody(owner_key)
        record = self._local(_sealed_to(envelope))
        ProviderKeys.unwrap_check(envelope, owner_key=owner_key, recipient_key_id=record.key_id,
                                  private_key=decode(record.private_key, 32))
        return True

    def reseal_sealed(self, envelope: dict, *, owner_key, signer, recipients, created_at: int) -> dict:
        """Re-seal under a fresh DEK (dekVersion + 1) after opening with this device's key."""
        from mobe.identity import ProviderKeys
        self._require_custody(owner_key)
        record = self._local(_sealed_to(envelope))
        return ProviderKeys.reseal(envelope, owner_key=owner_key, recipient_key_id=record.key_id,
                                   private_key=decode(record.private_key, 32), signer=signer,
                                   recipients=recipients, created_at=created_at)

    def revoke(self) -> dict:
        """Local disable/scrub only; NOT remote revocation or provider rewrap.

        This destructive primitive is intentionally not wired to a command.
        A future orchestrator must first satisfy the rewrap lifecycle.
        """
        with self._transaction(Deadline(15.0)) as connection:
            record = self._read(connection)
            if record.state == "quarantined":
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            for held in self._all(connection):
                if held.state != "revoked":
                    self._write(connection, replace(held, state="revoked", private_key=None))
            return self._all(connection)[0].public()
