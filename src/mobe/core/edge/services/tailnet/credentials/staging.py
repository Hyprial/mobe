# Decision record (tailnet-module-unification slice 5, 2026-12-13):
# - Relocated from core/domain/cells/kinds/user/device/tailnet/staging.py to
#   core/edge/services/tailnet/credentials/staging.py.
# - Uses mobe.kernel file-safety primitives and mobe.identity.TransportCredentialError
#   directly instead of private sibling imports from user/device/transport_*.
# - Preflight inspects every target, including any installed key, before unlinking
#   any file; terminal replay precedes confirmation, preflight, and every file access;
#   unlink attempts are latched before unlink so retries validate surviving inodes
#   and redo directory fsync.
"""Narrow offline discard of an owned, conclusively abandonable staging slot."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from typing import Any
from uuid import UUID

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from mobe.identity import TransportCredentialError
from mobe.kernel import (
    PrivateAccessUnsupported,
    fsync_directory,
    inspect_private_file,
    private_metadata_violation,
    read_private_file,
    secure_private_directory,
)

from .ports import TailnetCredentialError

TRANSPORT_SECRETS_RELPATH = "secrets/transport"
TRANSPORT_STAGED_RELPATH = "secrets/transport/staged"
TRANSPORT_KEY_RELPATH = "secrets/transport/device-key.pem"
TRANSPORT_STATE_RELPATH = "state/transport"
TRANSPORT_ENROLLMENT_RELPATH = "state/transport/enrollment.json"

_ENROLLMENT_KEYS = frozenset(
    {
        "operationId",
        "spkiSha256",
        "owner",
        "deviceUid",
        "expectedCredentialGeneration",
    }
)
_HEX_64 = re.compile(r"[0-9a-f]{64}\Z")
_DEVICE_UID = re.compile(r"[0-9a-f]{32}\Z")


def _fail(code: str, phase: str, outcome: str = "NOT_SENT") -> None:
    raise TailnetCredentialError(code, phase=phase, remote_outcome=outcome)


def _unsafe(message: str) -> TransportCredentialError:
    return TransportCredentialError("TRANSPORT_STORAGE_UNSAFE", message)


def read_safe_optional_file_beneath(
    path: Path, *, root: Path, mode: int
) -> bytes | None:
    try:
        parts = path.relative_to(root).parts
    except ValueError as error:
        raise _unsafe("transport credential file escapes its root") from error
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise _unsafe("transport credential file escapes its root")
    current = root
    try:
        for part in parts[:-1]:
            current = current / part
            if not current.exists():
                return None
            secure_private_directory(current, mode=None)
        return read_private_file(current / parts[-1], mode=mode)[0]
    except FileNotFoundError:
        return None
    except TransportCredentialError:
        raise
    except (OSError, PrivateAccessUnsupported) as error:
        raise _unsafe("transport credential file ancestry is unsafe") from error


def _preflight_directories(
    paths: tuple[Path, ...],
    *,
    root: Path,
    final_mode: int | None = None,
    require_owner: bool = False,
    require_present: bool = False,
) -> None:
    for path in paths:
        try:
            parts = path.relative_to(root).parts
        except ValueError as error:
            raise _unsafe("transport storage directory escapes its root") from error
        if not parts or any(part in {"", ".", ".."} for part in parts):
            raise _unsafe("transport storage directory escapes its root")
        root_metadata = root.lstat()
        if not stat.S_ISDIR(root_metadata.st_mode):
            raise _unsafe("transport storage directory is unsafe")
        try:
            if require_owner and private_metadata_violation(root, root_metadata, mode=None) is not None:
                raise _unsafe("transport storage directory is unsafe")
        except (OSError, PrivateAccessUnsupported) as error:
            raise _unsafe("transport storage directory is unsafe") from error
        current = root
        for index, part in enumerate(parts):
            current = current / part
            if not current.exists():
                if require_present:
                    raise _unsafe("transport storage directory is absent")
                break
            metadata = current.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise _unsafe("transport storage directory is unsafe")
            try:
                mode = (
                    final_mode
                    if final_mode is not None and index == len(parts) - 1
                    else None
                )
                secure_private_directory(current, mode=mode)
            except PrivateAccessUnsupported as error:
                raise _unsafe("transport storage directory is unsafe") from error


def _preflight_file(path: Path, mode: int) -> bool:
    try:
        inspect_private_file(path, mode=mode)
    except FileNotFoundError:
        return False
    except (OSError, PrivateAccessUnsupported) as error:
        raise _unsafe("transport credential file is unsafe") from error
    return True


def _path_present(path: Path) -> bool:
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        return False
    except (OSError, PrivateAccessUnsupported) as error:
        raise _unsafe("transport storage path is unsafe") from error
    if stat.S_ISLNK(metadata.st_mode) or (
        stat.S_ISREG(metadata.st_mode) and metadata.st_nlink != 1
    ):
        raise _unsafe("transport storage path is unsafe")
    return True


def _read_safe_file(path: Path, mode: int) -> bytes:
    try:
        return read_private_file(path, mode=mode)[0]
    except TransportCredentialError:
        raise
    except (OSError, PrivateAccessUnsupported) as error:
        raise _unsafe("transport credential file is unsafe") from error


def _read_json_if_present(path: Path) -> object | None:
    if not _path_present(path):
        return None
    try:
        return json.loads(_read_safe_file(path, 0o600).decode("utf-8"))
    except TransportCredentialError:
        raise
    except (OSError, UnicodeError, ValueError) as error:
        raise TransportCredentialError(
            "TRANSPORT_STAGING_CONFLICT",
            "transport enrollment staging record is invalid",
        ) from error


def _parse_enrollment(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping) or set(value) != _ENROLLMENT_KEYS:
        raise TransportCredentialError(
            "TRANSPORT_STAGING_CONFLICT",
            "transport enrollment staging record is invalid",
        )
    try:
        operation_id = value["operationId"]
        if (
            not isinstance(operation_id, str)
            or not operation_id
            or operation_id != operation_id.strip()
            or UUID(operation_id).version != 4
            or str(UUID(operation_id)) != operation_id
        ):
            raise ValueError("invalid operationId")
        spki = value["spkiSha256"]
        if not isinstance(spki, str) or _HEX_64.fullmatch(spki) is None:
            raise ValueError("invalid spkiSha256")
        owner = value["owner"]
        if not isinstance(owner, str) or not owner or owner != owner.strip():
            raise ValueError("invalid owner")
        device_uid = value["deviceUid"]
        if not isinstance(device_uid, str) or _DEVICE_UID.fullmatch(device_uid) is None:
            raise ValueError("invalid deviceUid")
        parsed_uid = UUID(hex=device_uid)
        if parsed_uid.version != 4 or parsed_uid.hex != device_uid:
            raise ValueError("invalid deviceUid")
        expected = value["expectedCredentialGeneration"]
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
            raise ValueError("invalid expectedCredentialGeneration")
        return {
            "operationId": operation_id,
            "spkiSha256": spki,
            "owner": owner,
            "deviceUid": device_uid,
            "expectedCredentialGeneration": expected,
        }
    except ValueError as error:
        raise TransportCredentialError(
            "TRANSPORT_STAGING_CONFLICT",
            "transport enrollment staging record is invalid",
        ) from error


def _load_private_key(path: Path) -> rsa.RSAPrivateKey:
    try:
        key = serialization.load_pem_private_key(
            _read_safe_file(path, 0o600), password=None
        )
    except UnsupportedAlgorithm:
        key = None
    except (OSError, TypeError, ValueError) as error:
        raise TransportCredentialError(
            "TRANSPORT_STAGING_CONFLICT", "transport staging key is unreadable"
        ) from error
    if key is None:
        raise TransportCredentialError(
            "TRANSPORT_STAGING_CONFLICT", "transport staging key is unreadable"
        )
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size != 2048:
        raise TransportCredentialError(
            "TRANSPORT_STAGING_CONFLICT", "transport staging key profile is invalid"
        )
    return key


def _public_spki_sha256(public_key: Any) -> str:
    encoded = public_key.public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return sha256(encoded).hexdigest()


@dataclass
class _Discard:
    key_marker: tuple | None
    enrollment_marker: tuple | None
    key_attempted: bool = False
    enrollment_attempted: bool = False


def _marker(path: Path) -> tuple:
    metadata = path.lstat()
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_uid,
        metadata.st_gid,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        sha256(_read_safe_file(path, 0o600)).hexdigest(),
    )


def _preflight(home: Path, op: Any) -> tuple[Path, Path, tuple | None, tuple | None]:
    staged = op.staged
    key = home / TRANSPORT_STAGED_RELPATH / op.operation_id / "key.pem"
    enrollment = home / TRANSPORT_ENROLLMENT_RELPATH
    if (
        staged._home != home
        or staged._key_path != key
        or staged.operation_id != op.operation_id
        or staged.owner != op.record.owner
        or staged.device_uid != op.record.device_uid
        or staged.expected_credential_generation
        != (op.target.credential_generation if op.target else 0)
    ):
        _fail("TAILNET_DISCARD_MISMATCH", "discard", op.outcome)
    _preflight_directories(
        (
            home / TRANSPORT_SECRETS_RELPATH,
            home / TRANSPORT_STAGED_RELPATH,
            key.parent,
            home / TRANSPORT_STATE_RELPATH,
        ),
        root=home,
        final_mode=0o700,
        require_owner=True,
        require_present=True,
    )
    key_present = _preflight_file(key, 0o600)
    enrollment_present = _preflight_file(enrollment, 0o600)
    committed = home / TRANSPORT_KEY_RELPATH
    committed_present = _preflight_file(committed, 0o600)
    progress = op.discard
    if (not key_present and not (progress and progress.key_attempted)) or (
        not enrollment_present and not (progress and progress.enrollment_attempted)
    ):
        _fail("TAILNET_DISCARD_MISMATCH", "discard", op.outcome)
    if enrollment_present:
        parsed = _parse_enrollment(_read_json_if_present(enrollment))
        if parsed != {
            "operationId": op.operation_id,
            "owner": staged.owner,
            "deviceUid": staged.device_uid,
            "expectedCredentialGeneration": staged.expected_credential_generation,
            "spkiSha256": staged.spki_sha256,
        }:
            _fail("TAILNET_DISCARD_MISMATCH", "discard", op.outcome)
    if key_present and (
        _public_spki_sha256(_load_private_key(key).public_key()) != staged.spki_sha256
    ):
        _fail("TAILNET_DISCARD_MISMATCH", "discard", op.outcome)
    if committed_present and (
        _public_spki_sha256(_load_private_key(committed).public_key())
        == staged.spki_sha256
    ):
        _fail("TAILNET_DISCARD_MISMATCH", "discard", op.outcome)
    key_marker = _marker(key) if key_present else None
    enrollment_marker = _marker(enrollment) if enrollment_present else None
    if progress and (
        (key_present and key_marker != progress.key_marker)
        or (enrollment_present and enrollment_marker != progress.enrollment_marker)
    ):
        _fail("TAILNET_DISCARD_MISMATCH", "discard", op.outcome)
    return key, enrollment, key_marker, enrollment_marker


def discard(home: Path, op: Any, *, confirmed: bool) -> dict[str, str]:
    if op.discard_receipt is not None:
        return dict(op.discard_receipt)
    if (
        confirmed is not True
        or op.kind not in ("enroll", "renew")
        or not op.origin_proven
        or op.phase == "COMMITTED"
        or not (
            op.outcome == "NOT_SENT"
            or (
                op.outcome == "REJECTED"
                and op.rejection is not None
                and op.rejection.outcome == "REJECTED"
                and op.rejection.retryable is False
                and op.rejection.operation_id == op.operation_id
            )
        )
    ):
        _fail("TAILNET_DISCARD_INELIGIBLE", "discard", op.outcome)
    try:
        key, enrollment, key_marker, enrollment_marker = _preflight(home, op)
        if op.discard is None:
            op.discard = _Discard(key_marker, enrollment_marker)
            op.phase = "DISCARD_PENDING"
        op.discard.key_attempted = True
        if key_marker is not None:
            key.unlink()
        fsync_directory(key.parent)
        op.discard.enrollment_attempted = True
        if enrollment_marker is not None:
            enrollment.unlink()
        fsync_directory(enrollment.parent)
    except OSError:
        raise TransportCredentialError(
            "TRANSPORT_DISCARD_IO", "transport staging discard is incomplete"
        ) from None
    op.discard_receipt = {"operationId": op.operation_id, "phase": "DISCARDED"}
    op.phase = "DISCARDED"
    return dict(op.discard_receipt)
