# Decision record (service grant device encryption key, 2026-11-26: a bounded lock wait):
# - ``locked()`` and ``ensure()`` take an optional timeout for this store's
#   own file lock.  The default is the 15 s every existing caller waited
#   before, so none of them changes behaviour.
# - A caller on a periodic maintenance path passes a short one.  Before this,
#   a lock held by another process stalled that path for the full default,
#   once per call.  A lock not obtained in time is reported as
#   ``USER_KEY_QUARANTINED``, the code the fence already uses for a refused
#   lock; the store adds no new error code.
# - Only the wait is bounded.  Everything inside the lock (the fence checks,
#   the read, the write) is unchanged, and a lock that is obtained still
#   serialises readers and writers exactly as before.
#
# Decision record (signer without an account, 2026-12-22, #1854):
# - A device uid or subject mismatch quarantines a record only when the
#   store's subject and device uid are known and still current. A store may
#   carry ``current``, which reads the account and device record again; it is
#   called only before such a decision, inside the file lock. When the store's
#   own pair is empty, or the records now say something else, the store knows
#   nothing about the record: it refuses with ``AccountUnavailable`` and writes
#   nothing. Before this, one such read made a valid key unusable.
# - The machine comparison keeps the rules of #1937 (KNOWN / ABSENT /
#   UNREADABLE); it does not need the account. With an UNREADABLE machine a
#   device or subject mismatch is refused, never written: USER_KEY_QUARANTINED
#   for an already quarantined record or against a known, current pair,
#   ``AccountUnavailable`` otherwise.
#
# Decision record (roster signing keys, 2026-12-21, design section 10):
# - ``ensure_absent_only()`` creates a key only for a home that never had one.
#   It is the daemon's own path, not a login: it opens no credential, takes
#   only this store's lock, and leaves every existing record byte-identical,
#   also one that belongs to another machine or account.
#   Another machine means what ``_read`` would quarantine (#1937): a changed
#   fallback without a machine id, or a known machine over the old fallback
#   fingerprint, still names this key.
# - A busy lock and an operating system error are subclasses of ``Error`` with
#   the same code, so only a caller that retries can tell them apart from a
#   quarantined key.
"""Fenced daemon-state key storage; only login replaces an existing key."""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.runtime.agent.home.provisioner import AgentHomeProvisioner
from mobe.kernel import (
    FileLockBusy,
    identity_slug,
    inspect_private_file,
    ipc_errors,
    log_machine_identity_change,
    machine_fallback_fingerprint,
    MachineIdentity,
    mkdir_private_directory,
    prepare_private_lock_file,
    private_access_supported,
    ProcessFileLock,
    read_private_file,
    warn_changed_fallback,
    write_private_file_atomic,
)
from .crypto import decode, generate, key_id
from .models import AccountUnavailable, Busy, Error, Record, StorageFault


def _write_key_record(path: Path, document: dict) -> None:
    data = (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")
    write_private_file_atomic(path, data, create_parent=False)


def unique_fields(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


class Store:
    def __init__(self, *, state_dir: Path, owner: str, subject: str,
                 device_uid: str, identity: MachineIdentity, current=None):
        self.state_dir = Path(state_dir)
        self.current = current
        self.owner = owner
        self.subject = subject
        self.device_uid = device_uid
        self.identity = identity
        self.fingerprint = identity.fingerprint
        self.identity_status = identity.status
        try:
            slug = identity_slug(owner)
            if (not self.state_dir.is_absolute() or slug in {".", ".."}
                    or not slug[0].isalnum() or len(slug) > 200):
                raise ValueError
        except (ValueError, TypeError, IndexError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None
        self.root = self.state_dir / "identity" / "user-keys" / slug

    @staticmethod
    def supported() -> bool:
        """No permissive fallback for missing privacy or locking primitives."""
        return private_access_supported()

    @staticmethod
    def require_supported() -> None:
        if not Store.supported():
            raise Error(ipc_errors.USER_KEY_UNBOUND)

    def prepare(self) -> None:
        """Fence before every operation, including access to a cached Store."""
        self.require_supported()
        paths = (self.state_dir, self.state_dir / "identity", self.root.parent, self.root)
        try:
            for index, path in enumerate(paths):
                if not (path.exists() or path.is_symlink()):
                    try:
                        mkdir_private_directory(path, parents=index == 0)
                    except FileExistsError:
                        pass
                AgentHomeProvisioner.safe_directory(
                    path, self.owner, "user-key", mode=None if index == 0 else 0o700)
        except OSError:
            raise StorageFault from None
        except (RuntimeError, ValueError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None

    @staticmethod
    def check_file(path: Path, *, absent: bool = False) -> None:
        Store.require_supported()
        try:
            inspect_private_file(path)
        except FileNotFoundError:
            if absent:
                return
            raise Error(ipc_errors.USER_KEY_ABSENT) from None
        except OSError:
            raise StorageFault from None
        except (RuntimeError, ValueError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None

    @contextmanager
    def locked(self, *, timeout: float = 15.0):
        """Hold this store's file lock; ``timeout`` bounds the wait for a lock held elsewhere.

        A lock that is not free within ``timeout`` seconds is reported as
        ``USER_KEY_QUARANTINED``, the same code as any other refused fence.
        """

        self.prepare()
        path = self.root / ".lock"
        lock = ProcessFileLock(path)
        try:
            try:
                before = prepare_private_lock_file(path)
                lock.acquire(timeout=timeout)
                if not os.path.samestat(before, inspect_private_file(path)):
                    raise Error(ipc_errors.USER_KEY_QUARANTINED)
                self.prepare()
            except Error:
                raise
            except FileLockBusy:
                raise Busy from None
            except OSError:
                raise StorageFault from None
            except (RuntimeError, ValueError):
                raise Error(ipc_errors.USER_KEY_QUARANTINED) from None
            yield
        finally:
            lock.release()

    def _write(self, record: Record) -> None:
        self.prepare()
        self.check_file(self.root / "key.json", absent=True)
        _write_key_record(self.root / "key.json", record.disk())

    def _read(self) -> Record:
        record = self._load()
        if self.fingerprint is None:
            if record.device_uid != self.device_uid or record.subject != self.subject:
                if self._stale() and record.state != "quarantined":
                    raise AccountUnavailable
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            return record
        if record.machine_fingerprint != self.fingerprint:
            if self.identity_status == "absent":
                warn_changed_fallback()
            elif (
                self.identity_status == "known"
                and record.state in {"unbound", "bound"}
                and record.machine_fingerprint == machine_fallback_fingerprint()
            ):
                record = replace(record, machine_fingerprint=self.fingerprint)
                self._write(record)
                log_machine_identity_change("updated", "unknown", self.identity.source)
            elif record.state != "quarantined":
                record = replace(record, state="quarantined")
                self._write(record)
                log_machine_identity_change("quarantined", "unknown", self.identity.source)
        if record.device_uid != self.device_uid or record.subject != self.subject:
            if record.state != "quarantined":
                if self._stale():
                    raise AccountUnavailable
                record = replace(record, state="quarantined")
                self._write(record)
        return record

    def _ours(self, record: Record) -> bool:
        """What ``_read`` would keep usable, decided without writing or warning."""
        if (record.device_uid, record.subject) != (self.device_uid, self.subject):
            return False
        return (record.machine_fingerprint == self.fingerprint or self.identity_status == "absent" or (
            self.identity_status == "known" and record.state in {"unbound", "bound"}
            and record.machine_fingerprint == machine_fallback_fingerprint()))

    def _load(self) -> Record:
        path = self.root / "key.json"
        self.check_file(path)
        try:
            raw, _ = read_private_file(path, max_bytes=16384)
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
            fields = {"schemaVersion", "algorithm", "keyId", "publicKey", "privateKey", "owner",
                      "subject", "deviceUid", "machineFingerprint", "createdAt", "state"}
            if (not isinstance(value, dict) or set(value) not in (fields, fields - {"privateKey"})
                    or type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1
                    or value["algorithm"] != "Ed25519"
                    or value["state"] not in {"unbound", "bound", "quarantined", "retired"}
                    or any(not isinstance(v, str) or not v for k, v in value.items() if k != "schemaVersion")
                    or value["owner"] != self.owner):
                raise ValueError
            public = decode(value["publicKey"], 32)
            if value["keyId"] != key_id(public):
                raise ValueError
            private = value.get("privateKey")
            if private is not None:
                if Ed25519PrivateKey.from_private_bytes(decode(private, 32)).public_key().public_bytes_raw() != public:
                    raise ValueError
            elif value["state"] not in {"retired", "quarantined"}:
                raise ValueError
            return Record(value["owner"], value["subject"], value["deviceUid"],
                          value["machineFingerprint"], value["keyId"], value["publicKey"],
                          private, value["createdAt"], value["state"])
        except OSError:
            raise StorageFault from None
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None

    def _stale(self) -> bool:
        """The subject and device uid this store compares with are unknown, or no longer current."""
        return not (self.subject and self.device_uid) or (
            self.current is not None and self.current() != (self.subject, self.device_uid))

    def mark_bound(self, expected_key_id: str) -> None:
        """Mark the verified local record bound after its binding was recorded."""
        with self.locked():
            record = self._read()
            if record.key_id != expected_key_id:
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            if record.state == "bound":
                return
            if record.state != "unbound" or record.private_key is None:
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            self._write(replace(record, state="bound"))

    def mark_revoked(self, expected_key_id: str) -> None:
        """Retire the verified local record after revocation of its key."""
        with self.locked():
            record = self._read()
            if record.key_id != expected_key_id:
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            if record.state == "retired":
                return
            if record.state not in {"unbound", "bound"} or record.private_key is None:
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            self._write(replace(record, state="retired"))

    def load_for_signing(self, *, lock_timeout: float = 15.0) -> Record:
        """Private material is consumed by the local signer, never an IPC handler."""
        with self.locked(timeout=lock_timeout):
            record = self._read()
            if record.state == "quarantined":
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            if record.state == "retired" or record.private_key is None:
                raise Error(ipc_errors.USER_KEY_UNBOUND)
            return record

    def status(self) -> dict:
        with self.locked():
            try:
                return self._read().public()
            except Error as error:
                if error.code != ipc_errors.USER_KEY_ABSENT:
                    raise
                return {"keyId": None, "publicKey": None, "state": "absent",
                        "bindingExp": None, "revocationSeq": None}

    def ensure(self, *, lock_timeout: float = 15.0) -> dict:
        """Idempotent login generation, without binding or network access.

        ``lock_timeout`` bounds the wait for the store's file lock; the
        default is the store's usual wait.
        """

        self._require_identity()
        with self.locked(timeout=lock_timeout):
            try:
                record = self._read()
            except Error as error:
                if error.code != ipc_errors.USER_KEY_ABSENT:
                    raise
            else:
                if record.state in {"unbound", "bound"}:
                    return record.public()
                quarantine = self.root / "quarantine"
                try:
                    mkdir_private_directory(quarantine, exist_ok=True)
                    AgentHomeProvisioner.safe_directory(quarantine, self.owner, "quarantine", mode=0o700)
                    destination = quarantine / (record.key_id + ".json")
                    self.check_file(destination, absent=True)
                    # Scrub the current file first. A crash can leave only a
                    # quarantined public record, never an archived private key.
                    record = replace(record, private_key=None)
                    self._write(record)
                    _write_key_record(destination, record.disk(include_private=False))
                except (OSError, RuntimeError, ValueError):
                    raise Error(ipc_errors.USER_KEY_QUARANTINED) from None
            return self._create()

    def ensure_absent_only(self, *, lock_timeout: float = 15.0) -> dict:
        """Create the first key of this home; never change or replace a record.

        A record of another account or machine is reported as quarantined
        without rewriting it. A quarantined copy without a current record
        also means that this home had a key, so none is created. An account
        that ``current`` no longer confirms creates nothing: ``AccountUnavailable``.
        """

        self._require_identity()
        with self.locked(timeout=lock_timeout):
            try:
                record = self._load()
            except Error as error:
                if error.code != ipc_errors.USER_KEY_ABSENT:
                    raise
            else:
                return (record if self._ours(record) else replace(record, state="quarantined")).public()
            try:
                with os.scandir(self.root / "quarantine") as entries:
                    if any(entries):
                        raise Error(ipc_errors.USER_KEY_QUARANTINED)
            except FileNotFoundError:
                pass
            if self._stale():
                raise AccountUnavailable
            return self._create()

    def _require_identity(self) -> None:
        if any(not isinstance(v, str) or not v or len(v) > 1024
               for v in (self.owner, self.subject, self.device_uid, self.fingerprint)):
            raise Error(ipc_errors.USER_KEY_ABSENT)

    def _create(self) -> dict:
        kid, public, private = generate()
        record = Record(self.owner, self.subject, self.device_uid, self.fingerprint,
                        kid, public, private, datetime.now(UTC).isoformat())
        self._write(record)
        return record.public()
