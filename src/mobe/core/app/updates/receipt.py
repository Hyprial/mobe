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
#   Legacy receipts omit it; when present, null, non-string, empty and relative
#   values are invalid. Track rewrites preserve the complete original receipt.
"""The installer receipt: track and the wheel the active script install came from."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

TRACKS = ("stable", "nightly", "internal")


RECEIPT_FILENAME = "install.json"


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
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("schema") != 1:
        return None
    install = record.get("install")
    if not isinstance(install, dict) or install.get("method") != "wheel":
        return None
    fields = {
        key: install.get(key)
        for key in ("track", "wheel_asset_name", "wheel_sha256", "installed_version")
    }
    if not all(isinstance(value, str) and value for value in fields.values()):
        return None
    if fields["track"] not in TRACKS:
        return None
    tool_dir = install.get("tool_dir")
    if "tool_dir" in install and (
        not isinstance(tool_dir, str) or not tool_dir or not Path(tool_dir).is_absolute()
    ):
        return None
    return InstallReceipt(
        path=path,
        track=fields["track"],
        wheel_asset_name=fields["wheel_asset_name"],
        wheel_sha256=fields["wheel_sha256"].lower(),
        installed_version=fields["installed_version"],
        record=record,
        tool_dir=tool_dir,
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
    if tool_dir is not None and (
        not isinstance(tool_dir, str) or not tool_dir or not Path(tool_dir).is_absolute()
    ):
        raise ValueError("tool_dir must be a nonempty absolute path")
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


def write_receipt_track(
    track: str, environ: Mapping[str, str] | None = None
) -> InstallReceipt:
    """Change only the track of an existing receipt."""

    if track not in TRACKS:
        raise ValueError(f"updateTrack must be one of {', '.join(TRACKS)}; got {track!r}")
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
    _replace_atomically(receipt.path, record)
    updated = read_install_receipt(environ)
    assert updated is not None
    return updated
