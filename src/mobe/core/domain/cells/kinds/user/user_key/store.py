# - The default file-lock wait is 15 s. Signer composition shares a 5 s
#   lock-wait budget between applying revocations and any failure recheck.
#   Failure to acquire the lock in time raises ``USER_KEY_QUARANTINED``.
# - Login and first device provisioning may generate signing keys. Startup
#   recovery for an existing device never generates; when switching to a saved
#   key it archives the displaced record under the same store lock as login.
# - Signer without a current account (#1854): a store whose subject or device
#   uid is empty refuses with ``AccountUnavailable`` before it touches a file.
#   Otherwise a device uid or subject mismatch quarantines a record only while
#   the pair is still current. ``current`` reads the account and device record
#   again; it is called only before such a decision, inside the file lock. A
#   stale pair says nothing about the record: refuse, and leave its state.
#   The machine comparison (#1937) does not depend on the pair being current.
# - First key without a login (roster signing keys, design section 10):
#   ``ensure_absent_only()`` creates a key only for a home that never had one.
#   It opens no credential, takes only this store's lock, and leaves every
#   existing record byte-identical, also one of another machine or account.
#   Another machine means what ``_check_identity`` would quarantine (#1937).
# - A busy lock and an operating system error are subclasses of ``Error`` with
#   the same code, so only a caller that retries can tell them apart from a
#   quarantined key. ``_read_record`` still raises the plain ``OSError``: the
#   scan of recovery copies keeps a copy it could not read, and removes only
#   one that it read and found invalid.
# - A recovery copy whose access is not private (2026-12-25, #1732) counts as
#   unreadable, not as invalid: it is kept, never restored and logged. A link, a
#   second name or a too large file is still invalid. A copy named after a
#   revoked key is removed unread: it holds that key or is invalid anyway. When
#   it cannot be removed it stays unreadable, so applying the revocation fails.
"""Fenced daemon-state signing key storage."""
from __future__ import annotations

import json
import logging
import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.runtime.agent.home.provisioner import AgentHomeProvisioner
from mobe.kernel import (
    FileLockBusy,
    fsync_directory,
    identity_slug,
    inspect_private_file,
    ipc_errors,
    log_machine_identity_change,
    machine_fallback_fingerprint,
    MachineIdentity,
    mkdir_private_directory,
    prepare_private_lock_file,
    private_access_supported,
    PrivateAccessUnsupported,
    ProcessFileLock,
    read_private_file,
    warn_changed_fallback,
    write_private_file_atomic,
)
from .crypto import decode, generate, key_id
from .models import AccessRefused, AccountUnavailable, Busy, Error, Record, StorageFault


_LOG = logging.getLogger(__name__)
_USABLE_STATES = frozenset({"unbound", "bound"})
_BACKUP_DAYS = 30
_BACKUP_LIMIT = 3
_MAX_RECORD_BYTES = 16384


@dataclass(frozen=True)
class _Backup:
    path: Path
    date: date
    record: Record

    def fresh(self, today: date) -> bool:
        return 0 <= (today - self.date).days <= _BACKUP_DAYS


@dataclass
class _BackupScan:
    backups: list[_Backup] = field(default_factory=list)
    invalid: set[Path] = field(default_factory=set)
    unreadable: set[Path] = field(default_factory=set)

    def eligible(self, today: date, revoked: frozenset[str]) -> dict[str, _Backup]:
        kept = {}
        for backup in sorted(self.backups, key=lambda item: (item.date, item.record.created_at, item.path.name)):
            key = backup.record.key_id
            if backup.record.private_key is not None and backup.fresh(today) and key not in revoked:
                kept.setdefault(key, backup)
        return kept


def _key_filename(key_id_value: str) -> str:
    return key_id_value.replace(":", "-", 1) + ".json"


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

    def prepare(self, *, create: bool = True) -> None:
        """Fence before every operation, including access to a cached Store."""
        self.require_supported()
        paths = (self.state_dir, self.state_dir / "identity", self.root.parent, self.root)
        try:
            for index, path in enumerate(paths):
                try:
                    path.lstat()
                except FileNotFoundError:
                    if not create:
                        raise Error(ipc_errors.USER_KEY_ABSENT) from None
                    try:
                        mkdir_private_directory(path, parents=index == 0)
                    except FileExistsError:
                        pass
                AgentHomeProvisioner.safe_directory(
                    path, self.owner, "user-key", mode=None if index == 0 else 0o700)
        except Error:
            raise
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
    def locked(self, *, timeout: float = 15.0, create: bool = True):
        """Hold this store's file lock; ``timeout`` bounds the wait for a lock held elsewhere.

        A lock that is not free within ``timeout`` seconds is reported as
        ``USER_KEY_QUARANTINED``, the same code as any other refused fence.
        """

        if not self.subject or not self.device_uid:
            raise AccountUnavailable
        self.prepare(create=create)
        path = self.root / ".lock"
        lock = ProcessFileLock(path)
        try:
            try:
                before = prepare_private_lock_file(path)
                lock.acquire(timeout=timeout)
                if not os.path.samestat(before, inspect_private_file(path)):
                    raise Error(ipc_errors.USER_KEY_QUARANTINED)
                self.prepare(create=False)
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

    def _read_record(self, path: Path) -> Record:
        try:
            raw, _ = read_private_file(path, max_bytes=_MAX_RECORD_BYTES)
        except PrivateAccessUnsupported:
            raise AccessRefused from None
        try:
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
            record = Record(value["owner"], value["subject"], value["deviceUid"],
                            value["machineFingerprint"], value["keyId"], value["publicKey"],
                            private, value["createdAt"], value["state"])
        except (RuntimeError, ValueError, TypeError, KeyError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None
        return record

    def _read_current(self) -> Record | None:
        path = self.root / "key.json"
        try:
            self.check_file(path)
        except Error as error:
            if error.code == ipc_errors.USER_KEY_ABSENT:
                return None
            raise
        try:
            return self._read_record(path)
        except OSError:
            raise StorageFault from None
        except (RuntimeError, ValueError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None

    def _same_account_device(self, record: Record) -> bool:
        return record.device_uid == self.device_uid and record.subject == self.subject

    def _matches(self, record: Record) -> bool:
        return (self.identity_status == "known" and self._same_account_device(record)
                and record.machine_fingerprint == self.fingerprint)

    def _ours(self, record: Record) -> bool:
        """What ``_check_identity`` would keep usable, decided without writing or warning."""
        if not self._same_account_device(record):
            return False
        return (record.machine_fingerprint == self.fingerprint or self.identity_status == "absent" or (
            self.identity_status == "known" and record.state in _USABLE_STATES
            and record.machine_fingerprint == machine_fallback_fingerprint()))

    def _check_identity(self, record: Record, *, persist: bool = True, upgrade_fallback: bool = True) -> Record:
        if self.fingerprint is None:
            if not self._same_account_device(record):
                if self._stale() and record.state != "quarantined":
                    raise AccountUnavailable
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            return record
        if record.state == "retired":
            return record
        wrong_machine = record.machine_fingerprint != self.fingerprint
        fallback_upgrade = (wrong_machine and self.identity_status == "known"
                            and record.state in _USABLE_STATES
                            and record.machine_fingerprint == machine_fallback_fingerprint())
        wrong_device_or_subject = not self._same_account_device(record)
        if persist and wrong_machine and self.identity_status == "absent":
            warn_changed_fallback()
        machine_refused = wrong_machine and self.identity_status == "known" and not fallback_upgrade
        unknown_account = (wrong_device_or_subject and not machine_refused
                           and record.state != "quarantined" and self._stale())
        if record.state != "quarantined" and (machine_refused or (wrong_device_or_subject and not unknown_account)):
            record = replace(record, state="quarantined")
            if persist:
                self._write(record)
                if machine_refused:
                    log_machine_identity_change("quarantined", "unknown", self.identity.source)
        elif fallback_upgrade and upgrade_fallback:
            record = replace(record, machine_fingerprint=self.fingerprint)
            if persist:
                self._write(record)
                log_machine_identity_change("updated", "unknown", self.identity.source)
        if unknown_account:
            raise AccountUnavailable
        return record

    def _stale(self) -> bool:
        """The subject and device uid this store compares with are no longer current."""
        return self.current is not None and self.current() != (self.subject, self.device_uid)

    def _read(self) -> Record:
        record = self._read_current()
        if record is None:
            raise Error(ipc_errors.USER_KEY_ABSENT)
        return self._check_identity(record)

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

    def _retire(self, record: Record) -> Record:
        retired = replace(record, state="retired", private_key=None)
        if retired != record:
            self._write(retired)
        return retired

    def current_revocation_pending(self, revoked_key_ids: frozenset[str], *, lock_timeout: float = 15.0) -> bool:
        """Read the persisted current record without applying machine identity checks."""
        try:
            with self.locked(timeout=lock_timeout):
                current = self._read_current()
                return current is not None and current.key_id in revoked_key_ids and current.state != "retired"
        except Error:
            raise
        except (OSError, RuntimeError, ValueError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None

    def apply_revocations(self, revoked_key_ids: frozenset[str], *, lock_timeout: float = 15.0) -> None:
        """Apply verified issuer revocations to local key records."""
        if not revoked_key_ids:
            return
        try:
            with self.locked(timeout=lock_timeout):
                current = self._read_current()
                if current is not None and current.key_id in revoked_key_ids:
                    self._retire(current)
                self._discard_revoked_backups(self._recovery_backups(revoked_key_ids), revoked_key_ids)
        except Error:
            raise
        except (OSError, RuntimeError, ValueError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None

    @staticmethod
    def _discard_revoked_backup(backup: _Backup) -> bool:
        scrubbed = backup.record.private_key is None
        if not scrubbed:
            try:
                _write_key_record(backup.path, backup.record.disk(include_private=False))
                scrubbed = True
            except (OSError, RuntimeError, ValueError):
                pass
        try:
            backup.path.unlink(missing_ok=True)
            fsync_directory(backup.path.parent)
        except (OSError, RuntimeError, ValueError):
            return scrubbed
        return True

    def _discard_revoked_backups(self, scan: _BackupScan, revoked: frozenset[str]) -> None:
        filenames = {_key_filename(key) for key in revoked}
        failed = any(path.name.partition("-")[2] in filenames for path in scan.unreadable)
        remaining = []
        for backup in scan.backups:
            if backup.record.key_id not in revoked:
                remaining.append(backup)
            elif not self._discard_revoked_backup(backup):
                failed = True
        if failed:
            raise Error(ipc_errors.USER_KEY_QUARANTINED)
        scan.backups = remaining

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

    def _archive_directory(self, *, recovery: bool = False, create: bool = False) -> Path | None:
        path = self.root / "quarantine"
        directories = (path, path / "recovery") if recovery else (path,)
        for directory in directories:
            if create:
                mkdir_private_directory(directory, exist_ok=True)
            try:
                directory.lstat()
            except FileNotFoundError:
                if not create:
                    return None
                raise
            AgentHomeProvisioner.safe_directory(directory, self.owner, "quarantine", mode=0o700)
            if create:
                fsync_directory(directory.parent)
        return directories[-1]

    @staticmethod
    def _sort_refused(path: Path, revoked: frozenset[str], scan: _BackupScan) -> None:
        """Remove a revoked copy that may not be read; keep any other plain file."""
        try:
            if path.name.partition("-")[2] in {_key_filename(key) for key in revoked}:
                path.unlink()
                fsync_directory(path.parent)
                return
            info = path.lstat()
        except OSError:
            scan.unreadable.add(path)
            return
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_RECORD_BYTES:
            scan.invalid.add(path)
            return
        scan.unreadable.add(path)
        _LOG.warning(
            "user key recovery copy kept but not used: its access is not private; in the "
            "quarantine/recovery directory of this user key, let only your own account read "
            "the files, then log in again"
        )

    def _recovery_backups(self, revoked: frozenset[str]) -> _BackupScan:
        scan = _BackupScan()
        directory = self._archive_directory(recovery=True)
        if directory is None:
            return scan
        for path in directory.iterdir():
            try:
                stamp = date.fromisoformat(path.name[:8])
                record = self._read_record(path)
                if (record.state != "quarantined"
                    or path.name != f"{stamp:%Y%m%d}-{_key_filename(record.key_id)}"):
                    raise ValueError
            except AccessRefused:
                self._sort_refused(path, revoked, scan)
            except (Error, ValueError):
                scan.invalid.add(path)
            except (OSError, RuntimeError):
                scan.unreadable.add(path)
            else:
                scan.backups.append(_Backup(path, stamp, record))
        return scan

    def _clean_backups(self, scan: _BackupScan, *, today: date, current: Record | None,
                       revoked: frozenset[str], protected: Path | None = None) -> None:
        eligible = scan.eligible(today, revoked)
        if current is not None:
            installed = eligible.pop(current.key_id, None)
            if installed is not None and installed.path == protected:
                protected = None
        keep = [item.path for item in eligible.values() if item.path != protected]
        if not scan.unreadable:
            available = _BACKUP_LIMIT - int(protected is not None)
            keep = keep[-available:]
        retained = set(keep) | {protected}
        remove = scan.invalid.copy()
        for backup in scan.backups:
            if backup.record.key_id in revoked:
                if not self._discard_revoked_backup(backup):
                    _LOG.warning("user key recovery cleanup failed")
            elif backup.path not in retained:
                remove.add(backup.path)
        for path in remove:
            try:
                path.unlink(missing_ok=True)
                fsync_directory(path.parent)
            except OSError:
                _LOG.warning("user key recovery cleanup failed")

    def _archive(self, record: Record, *, scan: _BackupScan, existing: _Backup | None,
                 today: date) -> Path | None:
        quarantine = self._archive_directory(create=True)
        destination = quarantine / _key_filename(record.key_id)
        self.check_file(destination, absent=True)
        protected = existing.path if record.state == "quarantined" and existing is not None else None
        if record.state == "quarantined" and record.private_key is not None:
            directory = self._archive_directory(recovery=True, create=True)
            name = f"{today:%Y%m%d}-{_key_filename(record.key_id)}"
            protected = existing.path if existing is not None else directory / name
            if protected in scan.unreadable:
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            self.check_file(protected, absent=True)
            _write_key_record(protected, record.disk())
            scan.invalid.discard(protected)
            if existing is None:
                scan.backups.append(_Backup(protected, today, record))
        if record.private_key is not None:
            record = replace(record, private_key=None)
            self._write(record)
        _write_key_record(destination, record.disk(include_private=False))
        return protected

    def _ensure_current(self, record: Record | None, *, today: date, revoked: frozenset[str],
                        existing_only: bool) -> Record:
        checked = None
        if record is not None:
            if record.key_id in revoked:
                checked = self._retire(record)
            else:
                checked = self._check_identity(record, persist=False, upgrade_fallback=not existing_only)
                if checked.state in _USABLE_STATES:
                    current = self._check_identity(record, upgrade_fallback=not existing_only)
                    return self._keep_current(current, today=today, revoked=revoked)
                if (checked.state == "quarantined" and checked.private_key is not None
                        and self._matches(checked)):
                    restored = replace(checked, state="unbound")
                    self._write(restored)
                    return self._keep_current(restored, today=today, revoked=revoked)
        retired = frozenset({checked.key_id} if checked is not None and checked.state == "retired" else ())
        revoked = revoked | retired
        scan = self._recovery_backups(revoked)
        if retired:
            self._discard_revoked_backups(scan, retired)
        eligible = scan.eligible(today, revoked)
        candidate = next((item.record for item in reversed(eligible.values()) if self._matches(item.record)), None)
        if candidate is None and scan.unreadable and not existing_only:
            raise Error(ipc_errors.USER_KEY_QUARANTINED)
        if record is not None and checked.state != "retired":
            checked = self._check_identity(record, upgrade_fallback=not existing_only)
        existing = eligible.get(checked.key_id) if checked is not None else None
        if candidate is None and existing_only:
            protected = (
                existing.path if existing is not None and checked is not None
                and checked.state == "quarantined" and checked.private_key is None else None
            )
            self._clean_backups(scan, today=today, current=None, revoked=revoked, protected=protected)
            if scan.unreadable or (checked is not None and checked.state == "quarantined"):
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            raise Error(ipc_errors.USER_KEY_ABSENT if checked is None else ipc_errors.USER_KEY_UNBOUND)
        protected = None
        if checked is not None:
            protected = self._archive(checked, scan=scan, existing=existing, today=today)
        if candidate is None:
            result = self._new_record()
        else:
            result = replace(candidate, state="unbound")
        self._write(result)
        self._clean_backups(scan, today=today, current=result, revoked=revoked, protected=protected)
        return result

    def _keep_current(self, current: Record, *, today: date, revoked: frozenset[str]) -> Record:
        try:
            scan = self._recovery_backups(revoked)
            self._clean_backups(scan, today=today, current=current, revoked=revoked)
        except (OSError, RuntimeError, ValueError):
            _LOG.warning("user key recovery cleanup failed")
        return current

    def ensure(self, *, lock_timeout: float = 15.0,
               revoked_key_ids: frozenset[str] | None = frozenset(), existing_only: bool = False) -> dict:
        """Ensure a local key. A None revocation snapshot means it could not be read."""
        self._require_identity()
        self.require_supported()
        try:
            if revoked_key_ids is None:
                self.root.lstat()
            with self.locked(timeout=lock_timeout, create=not existing_only):
                current = self._read_current()
                if revoked_key_ids is None:
                    if (current is not None and current.state in _USABLE_STATES
                        and self._same_account_device(current)
                        and (self.identity_status == "absent" or current.machine_fingerprint == self.fingerprint)):
                        return current.public()
                    raise Error(ipc_errors.USER_KEY_QUARANTINED)
                current = self._ensure_current(current, today=datetime.now(UTC).date(),
                                               revoked=revoked_key_ids, existing_only=existing_only)
                return current.public()
        except Error:
            raise
        except (OSError, RuntimeError, ValueError):
            raise Error(ipc_errors.USER_KEY_QUARANTINED) from None

    def ensure_absent_only(self, *, lock_timeout: float = 15.0) -> dict:
        """Create the first key of this home; never change or replace a record.

        A record of another account or machine is reported as quarantined
        without rewriting it. A quarantined copy without a current record
        also means that this home had a key, so none is created. An account
        that ``current`` no longer confirms creates nothing: ``AccountUnavailable``.
        """
        self._require_identity()
        with self.locked(timeout=lock_timeout):
            record = self._read_current()
            if record is not None:
                return (record if self._ours(record) else replace(record, state="quarantined")).public()
            try:
                with os.scandir(self.root / "quarantine") as entries:
                    if any(entries):
                        raise Error(ipc_errors.USER_KEY_QUARANTINED)
            except FileNotFoundError:
                pass
            if self._stale():
                raise AccountUnavailable
            record = self._new_record()
            self._write(record)
            return record.public()

    def _require_identity(self) -> None:
        if self.identity_status == "unreadable" or any(
            not isinstance(v, str) or not v or len(v) > 1024
            for v in (self.owner, self.subject, self.device_uid, self.fingerprint)
        ):
            raise Error(ipc_errors.USER_KEY_ABSENT)

    def _new_record(self) -> Record:
        kid, public, private = generate()
        return Record(self.owner, self.subject, self.device_uid, self.fingerprint,
                      kid, public, private, datetime.now(UTC).isoformat())
