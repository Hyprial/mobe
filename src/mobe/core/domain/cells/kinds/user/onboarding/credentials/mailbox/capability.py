"""Credential-side private capability storage for org-request mailboxes (Option A).

Decisions recorded here instead of inline:

* Authority-private capabilities live under
  ``<MOBE_HOME>/secrets/org-mailboxes/<sha256>.json`` using the kernel's
  ``secure_private_directory``, ``write_private_file_atomic`` (0600), and
  ``read_private_file`` (O_NOFOLLOW + metadata verification).
* External identifiers (``mailbox_id``, ``org_id``) are NEVER interpolated into
  filesystem paths; the filename is strictly a lowercase SHA-256 hex digest of
  ``normalized_issuer + NUL + mailbox_id`` to eliminate path traversal.
* Every stored record binds ``(version, issuer, uid, orgId, mailboxId,
  capability, createdAt)`` plus optional public timestamps (``createdAtMs``,
  ``expiresAtMs``) so ``lookup_mailbox_for_org`` can recover ``MailboxCreated``
  after a crash before org-meta commit without ever exposing ``capability``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path

from mobe.kernel import (
    PrivateAccessUnsupported,
    read_private_file,
    secure_private_directory,
    write_private_file_atomic,
)

from ...home_binding import normalize_issuer
from ....interface import (
    LocalMailbox,
    MailboxCapabilityMissing,
    MailboxCreated,
    MailboxPrincipalMismatch,
)
from ...ports import SECRETS_DIRNAME

MAILBOX_SECRETS_DIRNAME = "org-mailboxes"
CAPABILITY_RECORD_VERSION = 1
_MAX_RECORD_BYTES = 16384
_REQUIRED_KEYS = frozenset(
    {
        "version",
        "issuer",
        "uid",
        "owner",
        "orgId",
        "mailboxId",
        "capability",
        "createdAt",
    }
)
_OPTIONAL_KEYS = frozenset({"createdAtMs", "expiresAtMs"})


@dataclass(frozen=True, slots=True)
class StoredMailboxCapability:
    """Validated capability record held strictly inside the credential boundary."""

    issuer: str
    uid: str
    owner: str
    org_id: str
    mailbox_id: str
    capability: str
    created_at: str
    created_at_ms: int | None = None
    expires_at_ms: int | None = None

    def public_created(self) -> MailboxCreated:
        return MailboxCreated(
            mailbox_id=self.mailbox_id,
            issuer=self.issuer,
            created_at_ms=self.created_at_ms,
            expires_at_ms=self.expires_at_ms,
        )

    def __repr__(self) -> str:
        return (
            f"StoredMailboxCapability(mailbox_id={self.mailbox_id!r}, "
            f"org_id={self.org_id!r})"
        )

    __str__ = __repr__


def _store_dir(home: Path) -> Path:
    return Path(home) / SECRETS_DIRNAME / MAILBOX_SECRETS_DIRNAME


def _record_filename(normalized_issuer: str, mailbox_id: str) -> str:
    digest = hashlib.sha256(
        f"{normalized_issuer}\0{mailbox_id}".encode("utf-8")
    ).hexdigest()
    return f"{digest}.json"


def _record_path(home: Path, normalized_issuer: str, mailbox_id: str) -> Path:
    return _store_dir(home) / _record_filename(normalized_issuer, mailbox_id)


def _optional_timestamp(parsed: dict[str, object], key: str) -> int | None:
    if key not in parsed or parsed[key] is None:
        return None
    value = parsed[key]
    if type(value) is not int or value <= 0:
        raise MailboxCapabilityMissing("capability-corrupt")
    return value


def _parse_record(raw: bytes) -> StoredMailboxCapability:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise MailboxCapabilityMissing("capability-corrupt") from None
    if not isinstance(parsed, dict):
        raise MailboxCapabilityMissing("capability-corrupt")
    keys = set(parsed)
    if not _REQUIRED_KEYS <= keys or not keys <= (_REQUIRED_KEYS | _OPTIONAL_KEYS):
        raise MailboxCapabilityMissing("capability-corrupt")
    if parsed.get("version") != CAPABILITY_RECORD_VERSION:
        raise MailboxCapabilityMissing("capability-corrupt")
    values: dict[str, str] = {}
    for key in ("issuer", "uid", "owner", "orgId", "mailboxId", "capability", "createdAt"):
        item = parsed.get(key)
        if not isinstance(item, str) or not item:
            raise MailboxCapabilityMissing("capability-corrupt")
        values[key] = item
    try:
        issuer = normalize_issuer(values["issuer"])
    except ValueError:
        raise MailboxCapabilityMissing("capability-corrupt") from None
    return StoredMailboxCapability(
        issuer=issuer,
        uid=values["uid"],
        owner=values["owner"],
        org_id=values["orgId"],
        mailbox_id=values["mailboxId"],
        capability=values["capability"],
        created_at=values["createdAt"],
        created_at_ms=_optional_timestamp(parsed, "createdAtMs"),
        expires_at_ms=_optional_timestamp(parsed, "expiresAtMs"),
    )


def save_capability(
    home: Path,
    *,
    issuer: str,
    uid: str,
    owner: str,
    org_id: str,
    created: MailboxCreated,
    capability: str,
) -> None:
    """Persist an authority-private capability atomically under 0700/0600 permissions."""

    normalized = normalize_issuer(issuer)
    payload: dict[str, object] = {
        "version": CAPABILITY_RECORD_VERSION,
        "issuer": normalized,
        "uid": uid,
        "owner": owner,
        "orgId": org_id,
        "mailboxId": created.mailbox_id,
        "capability": capability,
        "createdAt": datetime.now(UTC).isoformat(),
    }
    if created.created_at_ms is not None:
        payload["createdAtMs"] = created.created_at_ms
    if created.expires_at_ms is not None:
        payload["expiresAtMs"] = created.expires_at_ms
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    try:
        secure_private_directory(Path(home) / SECRETS_DIRNAME, create=True)
        write_private_file_atomic(
            _record_path(home, normalized, created.mailbox_id), encoded, mode=0o600
        )
    except (OSError, PrivateAccessUnsupported):
        raise MailboxCapabilityMissing("capability-write-failed") from None


def load_capability(
    home: Path,
    *,
    issuer: str,
    uid: str,
    owner: str,
    mailbox_id: str,
) -> StoredMailboxCapability:
    """Load and verify the authority-private capability for ``(issuer, uid, owner, mailbox_id)``."""

    normalized = normalize_issuer(issuer)
    path = _record_path(home, normalized, mailbox_id)
    try:
        raw, _meta = read_private_file(path, mode=0o600, max_bytes=_MAX_RECORD_BYTES)
    except FileNotFoundError:
        raise MailboxCapabilityMissing("capability-missing") from None
    except (OSError, PrivateAccessUnsupported):
        raise MailboxCapabilityMissing("capability-unreadable") from None
    record = _parse_record(raw)
    if record.issuer != normalized or record.mailbox_id != mailbox_id:
        raise MailboxPrincipalMismatch("capability-binding-differs")
    if record.uid != uid or record.owner != owner:
        raise MailboxPrincipalMismatch("capability-uid-differs")
    return record


def capability_usable(home: Path, *, issuer: str, uid: str, owner: str, mailbox_id: str) -> bool:
    """Whether this account can operate the mailbox; a credential that cannot be read now raises."""

    try:
        load_capability(home, issuer=issuer, uid=uid, owner=owner, mailbox_id=mailbox_id)
    except MailboxPrincipalMismatch:
        return False
    except MailboxCapabilityMissing as error:
        if error.detail == "capability-unreadable":
            raise
        return False
    return True


def _bound_records(home: Path, *, issuer: str, uid: str, owner: str) -> list[StoredMailboxCapability]:
    """Readable records of ``(issuer, uid, owner)``, oldest first; an unreadable store raises."""

    normalized = normalize_issuer(issuer)
    directory = _store_dir(home)
    if not directory.is_dir():
        return []
    try:
        secure_private_directory(directory, create=False)
        entries = sorted(directory.iterdir())
    except (OSError, PrivateAccessUnsupported):
        raise MailboxCapabilityMissing("capability-unreadable") from None
    matches: list[StoredMailboxCapability] = []
    for entry in entries:
        if entry.suffix != ".json":
            continue
        try:
            raw, _meta = read_private_file(entry, mode=0o600, max_bytes=_MAX_RECORD_BYTES)
            record = _parse_record(raw)
        except (OSError, PrivateAccessUnsupported, MailboxCapabilityMissing):
            continue
        if (record.issuer, record.uid, record.owner) == (normalized, uid, owner):
            matches.append(record)
    return sorted(matches, key=lambda item: item.created_at)


def lookup_mailbox_record_for_org(
    home: Path,
    *,
    issuer: str,
    uid: str,
    owner: str,
    org_id: str,
) -> MailboxCreated | None:
    """Recover the bound local ``MailboxCreated`` for ``(issuer, uid, owner, org_id)``."""

    try:
        records = _bound_records(home, issuer=issuer, uid=uid, owner=owner)
    except MailboxCapabilityMissing:
        return None
    matches = [record for record in records if record.org_id == org_id]
    return matches[-1].public_created() if matches else None


def list_local_mailboxes(home: Path, *, issuer: str, uid: str, owner: str) -> tuple[LocalMailbox, ...]:
    """Local id, mailbox id and creation time of each held mailbox, never the capability."""

    rows = []
    for record in _bound_records(home, issuer=issuer, uid=uid, owner=owner):
        created = record.created_at_ms
        if created is None:
            try:
                created = int(datetime.fromisoformat(record.created_at).timestamp() * 1000)
            except ValueError:
                continue
        rows.append(LocalMailbox(record.org_id, record.mailbox_id, created))
    return tuple(rows)


def delete_capability(home: Path, *, issuer: str, mailbox_id: str) -> bool:
    """Delete a stored capability file for ``(issuer, mailbox_id)`` if present."""

    normalized = normalize_issuer(issuer)
    path = _record_path(home, normalized, mailbox_id)
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except OSError:
        raise MailboxCapabilityMissing("capability-delete-failed") from None
    return True


__all__ = [
    "CAPABILITY_RECORD_VERSION",
    "MAILBOX_SECRETS_DIRNAME",
    "StoredMailboxCapability",
    "capability_usable",
    "delete_capability",
    "list_local_mailboxes",
    "load_capability",
    "lookup_mailbox_record_for_org",
    "save_capability",
]
