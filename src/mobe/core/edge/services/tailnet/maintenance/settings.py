# Decision record (tailnet-module-unification slice 4, 2026-12-13):
# - Consolidates private tailnet settings helpers (durable_json_write,
#   tailnet_settings, pin_authority, private_inbound) from
#   forwarding/membership/settings.py into tailnet/maintenance/settings.py while
#   preserving exact on-disk paths, validation, and error codes.
# - same_authority (#2699): an address says how to reach the managing device, not which
#   device it is. While the address notice is on, two records that differ only there name
#   the same device. The recorded pin stays, except for a join that never finished, whose
#   new invitation replaces it.
"""Private tailnet settings."""

from __future__ import annotations

import json
from pathlib import Path

from mobe.core.edge.services.forwarding.policy import (
    ForwardingSidecarError,
    inbound_target_from_listener,
    loopback_inbound_supported,
    reserve_loopback_listener,
    validate_inbound_target,
)
from mobe.kernel import address_notice_enabled, atomic_json_write, fsync_directory


def durable_json_write(path: Path, value: dict) -> None:
    """Persist the file and its rename before a remote destructive operation."""
    atomic_json_write(path, value)
    fsync_directory(path.parent)


def _settings_record(home: Path) -> dict:
    try:
        record = json.loads((Path(home) / "settings.json").read_text())
    except FileNotFoundError:
        record = {}
    except (OSError, ValueError) as error:
        raise ForwardingSidecarError(
            "Invalid tailnet settings.", code="BAD_REQUEST"
        ) from error
    if not isinstance(record, dict) or not isinstance(record.get("forwarding", {}), dict):
        raise ForwardingSidecarError("Invalid tailnet settings.", code="BAD_REQUEST")
    return record


def tailnet_settings(home: Path) -> dict:
    section = _settings_record(home).get("forwarding", {}).get("tailnet", {})
    if not isinstance(section, dict):
        raise ForwardingSidecarError("Invalid tailnet settings.", code="BAD_REQUEST")
    store = section.get(
        "membershipStore", str(Path(home) / "tailnet" / "membership.json")
    )
    port = section.get("controlPort", 7448)
    pins = section.get("authorities", {})
    default = section.get("authorityDefault")
    if (
        not isinstance(store, str)
        or not Path(store).is_absolute()
        or type(port) is not int
        or not 1 <= port <= 65535
        or not isinstance(pins, dict)
        or default not in (None, "self")
    ):
        raise ForwardingSidecarError("Invalid tailnet settings.", code="BAD_REQUEST")
    return {
        "membershipStore": store,
        "controlPort": port,
        "authorities": pins,
        "authorityDefault": default,
    }


def same_authority(known: object, offered: object) -> bool:
    if address_notice_enabled() and isinstance(known, dict) and isinstance(offered, dict):
        known, offered = known | {"address": ""}, offered | {"address": ""}
    return known == offered


def pin_authority(
    home: Path, tailnet_id: str, authority: dict, *, replace: bool = False
) -> None:
    tailnet_settings(home)
    path = Path(home) / "settings.json"
    record = _settings_record(home)
    pins = (
        record.setdefault("forwarding", {})
        .setdefault("tailnet", {})
        .setdefault("authorities", {})
    )
    if tailnet_id in pins and not same_authority(pins[tailnet_id], authority):
        raise ForwardingSidecarError(
            "Explicit re-pin required.", code="AUTHORITY_PIN_MISMATCH"
        )
    if replace or tailnet_id not in pins:
        pins[tailnet_id] = authority
    durable_json_write(path, record)


def private_inbound(home: Path) -> str:
    directory = Path(home) / "tailnet"
    if loopback_inbound_supported():
        directory.mkdir(parents=True, exist_ok=True)
        return inbound_target_from_listener(reserve_loopback_listener())
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return validate_inbound_target("unix:" + str(directory / "zenoh.sock"))


__all__ = [
    "_settings_record",
    "durable_json_write",
    "pin_authority",
    "private_inbound",
    "same_authority",
    "tailnet_settings",
]
