"""Durable per-owner binding and revocation state for the mobe issuer.

Only verified documents are recorded. Revocation sequence and issued-at time
never move backwards, the revoked set only grows, and a same-sequence set
change is refused, so a restarted daemon cannot be rolled back to an older
revocation view. The file is private (0700 directory, 0600 file) and written
atomically under a process file lock.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from mobe.identity import UserKey
from mobe.kernel import identity_slug
from mobe.kernel import (
    ProcessFileLock,
    harden_private_path,
    ipc_errors,
    private_access_supported,
    read_private_file,
    secure_private_directory,
    write_private_file_atomic,
)

SCHEMA = 1
MAX_BYTES = 262144


def _text(value: object, maximum: int = 65536) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and not any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value)
    )


def _integer(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**53


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


class IssuerState:
    """One owner's verified binding and revocation documents for one issuer."""

    def __init__(self, *, state_dir: Path, owner: str, subject: str, issuer: str) -> None:
        if not all(_text(value, 1024) for value in (owner, subject, issuer)):
            raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED)
        self.state_dir = Path(state_dir)
        self.owner = owner
        self.subject = subject
        self.issuer = issuer
        try:
            slug = identity_slug(owner)
            if (not self.state_dir.is_absolute() or slug in {".", ".."}
                    or not slug[0].isalnum() or len(slug) > 200):
                raise ValueError
        except (ValueError, TypeError, IndexError):
            raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED) from None
        digest = hashlib.sha256(f"{issuer}\0{subject}".encode()).hexdigest()[:32]
        self.root = self.state_dir / "identity" / "user-key-issuer" / slug / digest
        self.path = self.root / "state.json"

    @staticmethod
    def supported() -> bool:
        return private_access_supported()

    def _prepare(self) -> None:
        if not self.supported():
            raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED)
        try:
            self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            for path in (
                self.state_dir,
                self.state_dir / "identity",
                self.state_dir / "identity" / "user-key-issuer",
                self.root.parent,
                self.root,
            ):
                path.mkdir(mode=0o700, exist_ok=True)
                harden_private_path(path, mode=0o700)
        except (OSError, RuntimeError, ValueError):
            raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED) from None

    @contextmanager
    def locked(self, *, timeout: float = 15.0) -> Iterator[None]:
        self._prepare()
        lock = ProcessFileLock(self.root / ".lock")
        try:
            lock.acquire(timeout=timeout)
        except (OSError, RuntimeError, ValueError):
            raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED) from None
        try:
            yield
        finally:
            lock.release()

    def _empty(self) -> dict[str, Any]:
        return {"schemaVersion": SCHEMA, "owner": self.owner,
                "issuer": self.issuer, "subject": self.subject,
                "bindings": {}, "revocations": None}

    def _load(self) -> dict[str, Any]:
        try:
            raw, _ = read_private_file(self.path, max_bytes=MAX_BYTES)
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        except FileNotFoundError:
            return self._empty()
        except (OSError, UnicodeError, ValueError, RuntimeError):
            raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED) from None
        if (not isinstance(value, dict)
                or set(value) != {"schemaVersion", "owner", "issuer", "subject",
                                  "bindings", "revocations"}
                or type(value.get("schemaVersion")) is not int
                or value.get("schemaVersion") != SCHEMA
                or value.get("owner") != self.owner
                or value.get("issuer") != self.issuer
                or value.get("subject") != self.subject
                or not isinstance(value.get("bindings"), dict)):
            raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED)
        for key_id, binding in value["bindings"].items():
            if (not isinstance(key_id, str) or not isinstance(binding, dict)
                    or set(binding) != {"publicKey", "deviceUid", "jwt", "expiresAt"}
                    or not _text(binding.get("publicKey"), 1024)
                    or not _text(binding.get("deviceUid"), 1024)
                    or not _text(binding.get("jwt"), 65536)
                    or not _integer(binding.get("expiresAt"))):
                raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED)
        revoked = value["revocations"]
        if revoked is not None:
            if (not isinstance(revoked, dict)
                    or set(revoked) != {"jwt", "seq", "issuedAt", "expiresAt", "keyIds"}
                    or not _text(revoked.get("jwt"), 65536)
                    or not _integer(revoked.get("seq"))
                    or not _integer(revoked.get("issuedAt"))
                    or not _integer(revoked.get("expiresAt"))
                    or not isinstance(revoked.get("keyIds"), list)
                    or any(not isinstance(key, str) for key in revoked["keyIds"])):
                raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED)
        return value

    def _save(self, value: dict[str, Any]) -> None:
        self._prepare()
        encoded = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")
        if len(encoded) > MAX_BYTES:
            raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED)
        write_private_file_atomic(self.path, encoded, mode=0o600)

    def _accept_revocations(
        self, value: dict[str, Any], revoked: Any, jwt: str
    ) -> bool:
        current = value["revocations"]
        if current is not None:
            previous_set = frozenset(current["keyIds"])
            if (revoked.seq < current["seq"] or revoked.issued_at < current["issuedAt"]
                    or not previous_set.issubset(revoked.revoked_key_ids)
                    or (revoked.seq == current["seq"]
                        and revoked.revoked_key_ids != previous_set)):
                return False
        value["revocations"] = {
            "jwt": jwt,
            "seq": revoked.seq,
            "issuedAt": revoked.issued_at,
            "expiresAt": revoked.expires_at,
            "keyIds": sorted(revoked.revoked_key_ids),
        }
        return True

    def record_revocation(self, *, revoked: Any, revocation_token: str) -> bool:
        """Persist verified revocation evidence without recording a binding."""
        if (revoked.sub != self.subject
                or not _text(revocation_token, 65536)):
            return False
        with self.locked():
            value = self._load()
            copy = dict(value)
            copy["bindings"] = dict(value["bindings"])
            for key_id in revoked.revoked_key_ids:
                copy["bindings"].pop(key_id, None)
            if not self._accept_revocations(copy, revoked, revocation_token):
                return False
            self._save(copy)
            return True

    def record(
        self,
        *,
        binding: Any,
        binding_token: str,
        revoked: Any,
        revocation_token: str,
    ) -> bool:
        """Record a verified binding and revocation pair; false on rollback."""
        if (binding.sub != self.subject or revoked.sub != self.subject
                or binding.key_id in revoked.revoked_key_ids
                or not _text(binding_token, 65536)
                or not _text(revocation_token, 65536)):
            return False
        with self.locked():
            value = self._load()
            copy = dict(value)
            copy["bindings"] = dict(value["bindings"])
            copy["bindings"][binding.key_id] = {
                "publicKey": binding.public_key,
                "deviceUid": binding.device_uid,
                "jwt": binding_token,
                "expiresAt": binding.expires_at,
            }
            if not self._accept_revocations(copy, revoked, revocation_token):
                return False
            self._save(copy)
            return True

    def binding_token(self, key_id: str) -> str | None:
        with self.locked():
            binding = self._load()["bindings"].get(key_id)
            return binding["jwt"] if binding else None

    def revocation_token(self) -> str | None:
        with self.locked():
            revoked = self._load()["revocations"]
            return revoked["jwt"] if revoked else None

    def recovery_revocations(self) -> frozenset[str] | None:
        """Read the atomic cached snapshot without creating or changing issuer files."""
        if not self.supported():
            return None
        try:
            identity = self.state_dir / "identity"
            for path in (self.state_dir, identity, identity / "user-key-issuer", self.root.parent, self.root):
                secure_private_directory(path, mode=None if path == self.state_dir else 0o700)
            revoked = self._load()["revocations"]
            if revoked is None:
                return frozenset()
            keys = revoked["keyIds"]
            if len(keys) > 4096 or len(set(keys)) != len(keys) or not all(map(UserKey.valid_key_id, keys)):
                return None
            return frozenset(keys)
        except FileNotFoundError:
            return frozenset()
        except (OSError, RuntimeError, ValueError, UserKey.Error):
            return None
