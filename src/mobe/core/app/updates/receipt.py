# Decisions (owner 2026-12-10):
# - The installer receipt ($XDG_CONFIG_HOME/mobe/install.json, default
#   ~/.config/mobe/install.json) is the single source of truth for the update
#   track.  Track belongs to the installation (one uv tool environment per
#   user), not to a mobe home: one machine may run several homes.
# - Location and schema are exactly what install.sh / install.ps1 write; a
#   successful upgrade rewrites the whole receipt in that schema, atomically, so
#   it always describes the active install.  `mobe config set updateTrack`
#   rewrites only the track.
# - Schema 1 optionally records the absolute uv tool root for native launchers.
#   Legacy receipts omit it. Both readers use the schema-1 format documented
#   in contract/cli/README.md. Track rewrites preserve the complete original receipt.
"""The installer receipt: track and the wheel the active script install came from."""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeGuard

from mobe.kernel import ProcessFileLock, atomic_json_write, fsync_directory

TRACKS = ("stable", "nightly", "internal")


RECEIPT_FILENAME = "install.json"
_TRACK_GENERATION = ".track-generation"
_MAX_RECEIPT_BYTES = 64 * 1024
_MAX_FIELD_CHARS = 1024
_WHEEL_FIELD = re.compile(r"[a-zA-Z0-9.!+_-]{1,1024}")
_DIGEST = re.compile(r"[a-fA-F0-9]{64}")


def _valid_tool_dir(value: object) -> TypeGuard[str]:
    if not isinstance(value, str) or not 0 < len(value) <= _MAX_FIELD_CHARS or "\0" in value:
        return False
    path = Path(value)
    return path.is_absolute() and ".." not in path.parts


def _matches(value: object, pattern: re.Pattern[str]) -> TypeGuard[str]:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class InstallReceipt:
    """The fields of a schema 1 installer receipt that upgrades rely on."""

    path: Path
    track: str
    wheel_asset_name: str
    wheel_sha256: str
    installed_version: str
    record: dict[str, Any]
    tool_dir: str | None = None
    _revision: tuple[object, int, int, int, int] | None = field(default=None, repr=False)


def _read_generation(path: Path) -> object:
    """Missing means legacy. An unreadable generation must never validate a previous snapshot."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        return object()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 128:
        return object()
    try:
        with path.open("rb") as stream:
            value = json.loads(stream.read(129))
    except (OSError, ValueError):
        return object()
    return value if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) else object()


def receipt_path(environ: Mapping[str, str] | None = None) -> Path:
    """Where the installers write the receipt on every platform."""

    env = os.environ if environ is None else environ
    config = env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config) / "mobe" / RECEIPT_FILENAME


def read_install_receipt(
    environ: Mapping[str, str] | None = None,
) -> InstallReceipt | None:
    """Return the receipt, or None when it is missing or not a valid schema 1 wheel receipt."""

    path = receipt_path(environ)
    try:
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            raw = stream.read(_MAX_RECEIPT_BYTES + 1)
        if len(raw) > _MAX_RECEIPT_BYTES:
            return None
        record = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(record, dict) or type(record.get("schema")) is not int or record["schema"] != 1:
        return None
    install = record.get("install")
    if not isinstance(install, dict) or install.get("method") != "wheel":
        return None
    track = install.get("track")
    name = install.get("wheel_asset_name")
    digest = install.get("wheel_sha256")
    version = install.get("installed_version")
    if (
        not isinstance(track, str) or track not in TRACKS
        or not _matches(version, _WHEEL_FIELD)
        or not _matches(name, _WHEEL_FIELD)
        or not _matches(digest, _DIGEST)
    ):
        return None
    tool_dir = install.get("tool_dir")
    if "tool_dir" in install and not _valid_tool_dir(tool_dir):
        return None
    return InstallReceipt(
        path=path,
        track=track,
        wheel_asset_name=name,
        wheel_sha256=digest.lower(),
        installed_version=version,
        record=record,
        tool_dir=tool_dir,
        _revision=(
            _read_generation(path.with_name(_TRACK_GENERATION)),
            info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns,
        ),
    )


def _replace_atomically(path: Path, record: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".install.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(record, separators=(",", ":")) + "\n")
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
    return path


def write_install_receipt(
    *,
    track: str,
    wheel_asset_name: str,
    wheel_sha256: str,
    installed_version: str,
    tool_dir: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Write the receipt for a verified wheel install, in the installers' schema."""

    if track not in TRACKS:
        raise ValueError(f"track must be one of {', '.join(TRACKS)}; got {track!r}")
    if tool_dir is not None and not _valid_tool_dir(tool_dir):
        raise ValueError("tool_dir must be a clean absolute path")
    if (
        not _matches(installed_version, _WHEEL_FIELD)
        or not _matches(wheel_asset_name, _WHEEL_FIELD)
        or not _matches(wheel_sha256, _DIGEST)
    ):
        raise ValueError("invalid wheel version, asset name or SHA-256 in install receipt")
    digest = wheel_sha256.lower()
    install = {
        "track": track,
        "method": "wheel",
        "installed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "selected_version": installed_version,
        "installed_version": installed_version,
        "wheel_version": installed_version,
        "wheel_asset_name": wheel_asset_name,
        "wheel_sha256": digest,
        "wheel_sha256_index": digest,
        "wheel_sha256_match": "true",
        "digest_verification": "pass",
        "degraded": "false",
    }
    if tool_dir is not None:
        install["tool_dir"] = tool_dir
    return _replace_atomically(receipt_path(environ), {"schema": 1, "install": install})


@contextmanager
def installation_lock(environ: Mapping[str, str] | None = None) -> Iterator[None]:
    """Serialize track edits and the short tool publication across all homes."""
    path = receipt_path(environ).with_name(".upgrade.lock")
    with ProcessFileLock(path) as lock:
        lock.acquire(timeout=0)
        yield


def require_recovered_install(environ: Mapping[str, str] | None = None) -> None:
    """Only a completed recovery may release the receipt for editing."""
    try:
        receipt_path(environ).with_name(".recovery-pending").lstat()
    except FileNotFoundError:
        return
    except OSError as error:
        raise OSError("Cannot verify installation recovery.") from error
    raise OSError("Run the original mobe command to recover the installation, then retry.")


def require_idle_install() -> None:
    """Check under the publication lock, before changing either tool directory."""
    require_recovered_install()
    users = receipt_path().with_name(".recovery-users")
    try:
        info = users.lstat()
    except FileNotFoundError:
        return
    except OSError as error:
        raise OSError("Cannot verify installation recovery.") from error
    try:
        if not stat.S_ISDIR(info.st_mode) or users.is_junction():
            raise OSError("Unexpected recovery directory")
        for path in users.iterdir():
            entry = path.lstat()
            if (
                not re.fullmatch(r"[a-f0-9]{32}\.lock", path.name)
                or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
                or ProcessFileLock(path).probe() != "free"
            ):
                raise OSError("Recovery in progress")
    except OSError as error:
        raise OSError("Exit the recovering mobe command before retrying the upgrade.") from error


def write_receipt_track(
    track: str, environ: Mapping[str, str] | None = None
) -> InstallReceipt:
    """Change only the track of an existing receipt."""

    if track not in TRACKS:
        raise ValueError(f"updateTrack must be one of {', '.join(TRACKS)}; got {track!r}")
    with installation_lock(environ):
        require_recovered_install(environ)
        return _write_receipt_track(track, environ)


def _write_receipt_track(track: str, environ: Mapping[str, str] | None) -> InstallReceipt:
    receipt = read_install_receipt(environ)
    if receipt is None:
        raise ValueError(
            f"no installer receipt at {receipt_path(environ)}; only a script "
            "install (install.sh / install.ps1) has an update track"
        )
    record = dict(receipt.record)
    install = dict(record["install"])
    install["track"] = track
    record["install"] = install
    atomic_json_write(receipt.path.with_name(_TRACK_GENERATION), secrets.token_hex(16))
    fsync_directory(receipt.path.parent, require_directory_capability=True)
    _replace_atomically(receipt.path, record)
    updated = read_install_receipt(environ)
    assert updated is not None
    return updated
