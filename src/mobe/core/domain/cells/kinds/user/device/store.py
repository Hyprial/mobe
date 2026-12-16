"""Where the device's tailcat files live, and the record's read/write.

Four relpaths, one home: the sidecar writes the key file (``genkey``) and
the address file (``forward``); the daemon writes the rollback-safe public
record and a P1 identity sibling.  All four
live under the mobe home so a wiped home is a wiped device identity —
the same locality rule the rest of the home follows.

Both writers preserve the rollback-compatible JSON serialization. POSIX
keeps the existing atomic 0600 write. Windows verifies the new file's ACL
before publishing it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from mobe.core.domain.cells.kinds.user.device.models import DeviceRecord
from mobe.kernel import (
    PrivateAccessUnsupported,
    atomic_json_write,
    mkdir_private_directory,
    posix_metadata_enforced,
    write_private_file_atomic,
)

__all__ = [
    "ADDRESS_RELPATH",
    "DEVICE_KEY_RELPATH",
    "DEVICE_RECORD_RELPATH",
    "address_path",
    "device_key_path",
    "device_record_path",
    "read_device_record",
    "write_device_record",
]

#: 0600, produced by the sidecar's ``genkey``; Python never writes this.
DEVICE_KEY_RELPATH = "secrets/tailcat/device-key.json"
#: The record's public half; may be published into an org directory.
DEVICE_RECORD_RELPATH = "state/tailcat/device.json"
#: P1 immutable id and display name. Kept separate so older strict readers
#: continue to accept ``device.json`` during rollback.
DEVICE_IDENTITY_RELPATH = "state/tailcat/device-identity.json"
#: The sidecar-written local Tailcat address (secret, 0600).
ADDRESS_RELPATH = "state/tailcat/address"


def device_key_path(home: Path) -> Path:
    """The device key file under ``home`` (sidecar input)."""
    return Path(home) / DEVICE_KEY_RELPATH


def device_record_path(home: Path) -> Path:
    """The device record under ``home`` (public, publishable)."""
    return Path(home) / DEVICE_RECORD_RELPATH


def _device_identity_path(home: Path) -> Path:
    return Path(home) / DEVICE_IDENTITY_RELPATH


def address_path(home: Path) -> Path:
    """The sidecar-written Tailcat address under ``home`` (secret)."""
    return Path(home) / ADDRESS_RELPATH


def read_device_record(
    home: Path,
    *,
    file_reader: Callable[[Path], bytes | None] | None = None,
) -> DeviceRecord | None:
    """Read the record; ``None`` when absent, ``ValueError`` when corrupt.

    A missing record is a normal state (before first login); a present but
    unparseable one is an operator situation worth naming, not papering
    over with a reset.  A caller that owns stricter storage rules can provide
    a no-follow ``file_reader`` without duplicating device-record parsing.
    """
    reader = file_reader or _read_file_if_present
    path = device_record_path(home)
    raw = reader(path)
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError as error:
        raise ValueError(f"device record at {path} is not valid JSON: {error}") from error
    record = DeviceRecord.from_record(parsed)
    identity_path = _device_identity_path(home)
    identity_raw = reader(identity_path)
    if identity_raw is None:
        return record
    try:
        identity = json.loads(identity_raw)
    except ValueError as error:
        raise ValueError(
            f"device identity at {identity_path} is not valid JSON: {error}"
        ) from error
    return record.with_identity_record(identity)


def _read_file_if_present(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def write_device_record(home: Path, record: DeviceRecord) -> None:
    """Atomically write the rollback-safe record and P1 identity sibling."""

    _write_private_record(device_record_path(home), record.as_record())
    identity_path = _device_identity_path(home)
    if record.device_uid is None:
        identity_path.unlink(missing_ok=True)
    else:
        _write_private_record(identity_path, record.as_identity_record())


def _write_private_record(path: Path, value: object) -> None:
    if posix_metadata_enforced():
        atomic_json_write(path, value)
        return
    data = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        mkdir_private_directory(path.parent, parents=True, exist_ok=True)
        write_private_file_atomic(path, data, create_parent=False)
    except PrivateAccessUnsupported as error:
        raise PermissionError("device record storage is unsafe") from error
