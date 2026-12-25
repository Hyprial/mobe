# - Keys live in the private database of ``storage`` (#1732). Each operation is
#   one transaction there; key files of earlier versions are moved in first.
# - The default wait for a busy database is 15 s. Signer composition shares a 5 s
#   budget between applying revocations and any failure recheck. A database that
#   stays busy raises ``USER_KEY_QUARANTINED``.
# - Login and first device provisioning may generate signing keys. Startup
#   recovery for an existing device never generates; switching to a saved key sets
#   the displaced one aside in the same transaction.
# - Signer without a current account (#1854): a store whose subject or device
#   uid is empty refuses with ``AccountUnavailable`` before it touches a file.
#   Otherwise a device uid or subject mismatch quarantines a record only while
#   the pair is still current. ``current`` reads the account and device record
#   again; it is called only before such a decision, inside the transaction. A
#   stale pair says nothing about the record: refuse, and leave its state.
#   The machine comparison (#1937) does not depend on the pair being current.
# - First key without a login (roster signing keys, design section 10):
#   ``ensure_absent_only()`` creates a key only for a home that never had one.
#   It opens no credential and changes no existing record, also not one of another
#   machine or account. Another machine means what ``_check_identity`` would
#   quarantine (#1937).
# - "Never had a key" and "cannot tell" are different answers: a damaged or
#   non-private database or key file always raises and never counts as absent.
# - A busy database and an operating system error are subclasses of ``Error`` with
#   the same code, so only a caller that retries can tell them apart from a
#   quarantined key.
# - A read creates no database. The first key, the first file moved, or the first
#   revocation does: a copy that turns up later must meet the revocation.
# - ``root`` and its file lock now serve the audit log only. The log is appended
#   on refusals too, which must not create a key database.
"""Fenced daemon-state signing key storage."""
from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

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
    warn_changed_fallback,
)
from .crypto import generate
from .models import AccountUnavailable, Busy, Error, Record, StorageFault
from .storage import Deadline, KeyDatabase, LegacySigningFiles, SigningRows


_LOG = logging.getLogger(__name__)
_USABLE_STATES = frozenset({"unbound", "bound"})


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
        self._database = KeyDatabase(self.state_dir)
        self._files = LegacySigningFiles(self.root, owner)

    @staticmethod
    def supported() -> bool:
        """No permissive fallback for missing privacy or locking primitives."""
        return private_access_supported()

    @staticmethod
    def require_supported() -> None:
        if not Store.supported():
            raise Error(ipc_errors.USER_KEY_UNBOUND)

    def prepare(self, *, create: bool = True) -> None:
        """Fence the audit directory before every use, including through a cached Store."""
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
        """Hold the audit log's file lock; ``timeout`` bounds the wait for a lock held elsewhere.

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

    def _check_identity(self, rows: SigningRows, record: Record, *, persist: bool = True,
                        upgrade_fallback: bool = True) -> Record:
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
                rows.update(record)
                if machine_refused:
                    log_machine_identity_change("quarantined", "unknown", self.identity.source)
        elif fallback_upgrade and upgrade_fallback:
            record = replace(record, machine_fingerprint=self.fingerprint)
            if persist:
                rows.update(record)
                log_machine_identity_change("updated", "unknown", self.identity.source)
        if unknown_account:
            raise AccountUnavailable
        return record

    def _stale(self) -> bool:
        """The subject and device uid this store compares with are no longer current."""
        return self.current is not None and self.current() != (self.subject, self.device_uid)

    @contextmanager
    def _rows(self, wait: Deadline, *, create: bool = False) -> Iterator[SigningRows]:
        """One transaction on this account's rows; ``USER_KEY_ABSENT`` without a database."""
        with self._database.transaction(timeout=wait.left(), create=create) as connection:
            yield SigningRows(connection, self.owner)

    def _open(self, lock_timeout: float) -> Deadline:
        """Refuse a store without an account, then start this operation's wait budget."""
        if not self.subject or not self.device_uid:
            raise AccountUnavailable
        self.require_supported()
        return Deadline(lock_timeout)

    def _move_files(self, wait: Deadline, *, copies: bool = False,
                    revoked: frozenset[str] = frozenset()) -> bool:
        """Move older key files into the database; answer whether a copy had to stay unread.

        Revocations are recorded first, so a file that can only be read later is
        still blocked. The files are removed after what they say was read back.
        """
        pending = self._files.has_current() or (copies and self._files.has_quarantine())
        known = revoked
        if revoked:
            with self._rows(wait, create=True) as rows:
                rows.revoke(revoked)
        if not pending:
            return False
        if copies and self._database.present():
            with self._rows(wait) as rows:
                known = revoked | rows.revoked()
        found = self._files.collect(copies=copies, revoked=known)
        if found.ignored and (found.moved or not self._recorded(wait)):
            _LOG.warning("user key recovery files kept but not used: they are not valid copies of this account's key")
        if found.current is not None or found.copies or found.archived:
            today = _today()
            with self._rows(wait, create=True) as rows:
                rows.adopt(found, today)
            with self._rows(wait) as rows:
                if not rows.holds(found, today):
                    raise Error(ipc_errors.USER_KEY_QUARANTINED)
        self._files.remove(found)
        return found.unread

    def _read(self, rows: SigningRows) -> Record:
        record = rows.current()
        if record is None:
            raise Error(ipc_errors.USER_KEY_ABSENT)
        return self._check_identity(rows, record)

    def presence(self, *, lock_timeout: float = 15.0) -> str:
        """``never`` or ``present``, without changing anything; raise when that cannot be told.

        The database is asked again last: another process may have moved the files
        there after the first look.
        """
        wait = self._open(lock_timeout)
        if (self._recorded(wait)
                or (self._files.has_current() and self._files.read_current() is not None)
                or self._files.has_quarantine() or self._recorded(wait)):
            return "present"
        return "never"

    def _recorded(self, wait: Deadline) -> bool:
        if not self._database.present():
            return False
        with self._rows(wait) as rows:
            return rows.known()

    def mark_bound(self, expected_key_id: str) -> None:
        """Mark the verified local record bound after its binding was recorded."""
        wait = self._open(15.0)
        self._move_files(wait)
        with self._rows(wait) as rows:
            record = self._read(rows)
            if record.key_id != expected_key_id:
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            if record.state == "bound":
                return
            if record.state != "unbound":
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            rows.update(replace(record, state="bound"))

    def current_revocation_pending(self, revoked_key_ids: frozenset[str], *, lock_timeout: float = 15.0) -> bool:
        """Read the persisted current record without applying machine identity checks."""
        wait = self._open(lock_timeout)
        self._move_files(wait)
        if not self._database.present():
            return False
        with self._rows(wait) as rows:
            current = rows.current()
            return current is not None and current.key_id in revoked_key_ids and current.state != "retired"

    def apply_revocations(self, revoked_key_ids: frozenset[str], *, lock_timeout: float = 15.0) -> None:
        """Record verified issuer revocations and clear the matching private halves."""
        if revoked_key_ids:
            self._move_files(self._open(lock_timeout), copies=True, revoked=revoked_key_ids)

    def load_for_signing(self, *, lock_timeout: float = 15.0) -> Record:
        """Private material is consumed by the local signer, never an IPC handler."""
        wait = self._open(lock_timeout)
        self._move_files(wait)
        with self._rows(wait) as rows:
            record = self._read(rows)
        if record.state == "quarantined":
            raise Error(ipc_errors.USER_KEY_QUARANTINED)
        if record.state == "retired" or record.private_key is None:
            raise Error(ipc_errors.USER_KEY_UNBOUND)
        return record

    def status(self) -> dict:
        wait = self._open(15.0)
        self._move_files(wait)
        try:
            with self._rows(wait) as rows:
                return self._read(rows).public()
        except Error as error:
            if error.code != ipc_errors.USER_KEY_ABSENT:
                raise
            return {"keyId": None, "publicKey": None, "state": "absent",
                    "bindingExp": None, "revocationSeq": None}

    def _ensure_current(self, rows: SigningRows, *, today: date, unread: bool, existing_only: bool) -> Record:
        rows.current()
        rows.prune(today, count=False)
        record = checked = rows.current()
        if record is not None:
            checked = self._check_identity(rows, record, persist=False, upgrade_fallback=not existing_only)
            if checked.state in _USABLE_STATES:
                current = self._check_identity(rows, record, upgrade_fallback=not existing_only)
                rows.prune(today, count=not unread)
                return current
            if checked.state == "quarantined" and checked.private_key is not None and self._matches(checked):
                restored = replace(checked, state="unbound")
                rows.install(restored)
                rows.prune(today, count=not unread)
                return restored
        candidate = next((saved for saved in reversed(rows.saved()) if self._matches(saved)), None)
        if candidate is None and unread and not existing_only:
            raise Error(ipc_errors.USER_KEY_QUARANTINED)
        if record is not None:
            checked = self._check_identity(rows, record, upgrade_fallback=not existing_only)
        reserved = None if checked is None else checked.key_id
        if candidate is None and existing_only:
            rows.prune(today, reserved=reserved, count=not unread)
            if unread or (checked is not None and checked.state == "quarantined"):
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            raise Error(ipc_errors.USER_KEY_ABSENT if checked is None else ipc_errors.USER_KEY_UNBOUND)
        if checked is not None:
            rows.set_aside(checked, today)
        result = self._new_record() if candidate is None else replace(candidate, state="unbound")
        rows.install(result)
        rows.prune(today, reserved=reserved, count=not unread)
        return result

    def ensure(self, *, lock_timeout: float = 15.0,
               revoked_key_ids: frozenset[str] | None = frozenset(), existing_only: bool = False) -> dict:
        """Ensure a local key. A None revocation snapshot means it could not be read."""
        self._require_identity()
        wait = self._open(lock_timeout)
        if revoked_key_ids is None:
            return self._usable_without_snapshot(wait).public()
        unread = self._move_files(wait, copies=True, revoked=revoked_key_ids)
        if unread and not self._database.present():
            raise Error(ipc_errors.USER_KEY_QUARANTINED)
        with self._rows(wait, create=not existing_only) as rows:
            return self._ensure_current(
                rows, today=_today(), unread=unread, existing_only=existing_only).public()

    def _usable_without_snapshot(self, wait: Deadline) -> Record:
        """The current key when it needs neither recovery nor cleanup; nothing else is decided."""
        self._move_files(wait)
        if self._database.present():
            with self._rows(wait) as rows:
                current = rows.current()
                if (current is not None and current.state in _USABLE_STATES
                    and self._same_account_device(current)
                    and (self.identity_status == "absent" or current.machine_fingerprint == self.fingerprint)):
                    return current
        raise Error(ipc_errors.USER_KEY_QUARANTINED)

    def ensure_absent_only(self, *, lock_timeout: float = 15.0) -> dict:
        """Create the first key of this home; never change or replace a record.

        A record of another account or machine is reported as quarantined
        without rewriting it. Any other trace of an earlier key also means that
        this home had one, so none is created. An account that ``current`` no
        longer confirms creates nothing: ``AccountUnavailable``.
        """
        self._require_identity()
        wait = self._open(lock_timeout)
        self._move_files(wait)
        had_key = self._files.has_quarantine()
        if not self._database.present():
            if had_key:
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            if self._stale():
                raise AccountUnavailable
        with self._rows(wait, create=True) as rows:
            record = rows.current()
            if record is not None:
                return (record if self._ours(record) else replace(record, state="quarantined")).public()
            if had_key or rows.known():
                raise Error(ipc_errors.USER_KEY_QUARANTINED)
            if self._stale():
                raise AccountUnavailable
            record = self._new_record()
            rows.install(record)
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


def _today() -> date:
    return datetime.now(UTC).date()
