# Decision record (core boundary slice 1, 2026-12-19, #1332):
# - Relocates daemon_forwarding_environment and _stored_derp_map_url from
#   core/app/configuration/impl/forwarding_config.py into the unified tailnet
#   sidecar package and exposes daemon_forwarding_environment on the declared
#   mobe.core.edge.services.tailnet public face so
#   core/edge/services/forwarding/membership/maintenance.py no longer imports
#   core/app.
# - The tailcat binary locator and its error type are parameters, passed by
#   the core/app wrapper and by offline re-pin.  The tailnet face is reachable
#   from the agent-SDK launch policy chain, and importing the network adapter
#   here would pull its route delivery and the lark adapter into that chain.
# - Slot wire (stable-zenoh-session-slots §4): the sidecar listens on every
#   slot at ``up``, in hold mode.  The fixed pool is the only way forwarding
#   dials; a later ``map-peer`` naming a slot beyond this list implies a
#   lazily-bound listener (unix, or kernel-assigned loopback TCP on Windows).
"""Tailcat forwarding sidecar launch environment construction."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path

from mobe.kernel import (
    DEFAULT_PEER_PORT,
    FORWARDING_COMMAND_ENV,
    FORWARDING_SETTINGS_KEY,
    FORWARDING_TARGET_ENV,
    FORWARDING_UP_ENV,
    ForwardingConfigurationError,
    TAILCAT_DERP_ENV,
)


def _stored_derp_map_url(mobe_home: Path) -> str | None:
    """Return the configured HTTPS DERP map URL, or None for the default map."""

    path = Path(mobe_home) / "settings.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ForwardingConfigurationError(
            "FORWARDING_DERP_INVALID", f"cannot parse {path}: {error}"
        ) from error
    section = record.get(FORWARDING_SETTINGS_KEY) if isinstance(record, dict) else None
    raw = section.get("derpMapURL") if isinstance(section, dict) else None
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.startswith("https://"):
        raise ForwardingConfigurationError(
            "FORWARDING_DERP_INVALID",
            f"{path}: {FORWARDING_SETTINGS_KEY}.derpMapURL must be an https URL",
        )
    return raw


def daemon_forwarding_environment(
    mobe_home: Path,
    environ: Mapping[str, str],
    *,
    node_id: str,
    locate_sidecar: Callable[[Path, Mapping[str, str]], Path],
    sidecar_error: type[Exception],
) -> dict[str, str]:
    """Return managed v7 sidecar launch variables, or none when not configured.

    The sidecar binary is the installed ``mobe-tailcat`` (located via
    ``MOBE_TAILCAT_BINARY`` or ``$MOBE_HOME/bin``); the device key and
    its published record must already exist (login ensures them).  Nothing
    here joins, downloads or generates anything.
    """

    raw_target = environ.get(FORWARDING_TARGET_ENV, "").strip()
    if not raw_target:
        return {}
    from mobe.core.edge.services.forwarding.policy import (
        FORWARD_PROTOCOL_VERSION,
        ForwardingSidecarError,
        validate_managed_inbound_target,
    )
    from mobe.core.edge.services.forwarding.slots.store import SlotAssignments
    from mobe.core.edge.services.tailnet.maintenance import tailnet_settings
    from mobe.identity import address_path, device_key_path, read_device_record

    try:
        target = validate_managed_inbound_target(raw_target)
    except ForwardingSidecarError as error:
        raise ForwardingConfigurationError("FORWARDING_TARGET_INVALID", str(error)) from error
    settings = tailnet_settings(mobe_home)

    home = Path(mobe_home)
    try:
        binary = locate_sidecar(home, environ)
    except sidecar_error as error:
        raise ForwardingConfigurationError(
            "FORWARDING_SIDECAR_MISSING", str(error)
        ) from error
    key_file = device_key_path(home)
    if not key_file.is_file() or read_device_record(home) is None:
        raise ForwardingConfigurationError(
            "FORWARDING_DEVICE_MISSING",
            f"forwarding requires a device key and record under {home}; "
            "run mobe login first",
        )

    up: dict[str, object] = {
        "v": FORWARD_PROTOCOL_VERSION,
        "op": "up",
        "keyFile": str(key_file),
        "membershipStore": settings["membershipStore"],
        "owner": read_device_record(home).owner,
        "deviceId": read_device_record(home).device_id,
        "controlPort": settings["controlPort"],
        "addressFile": str(address_path(home)),
        "inboundTarget": target,
        "peerPort": DEFAULT_PEER_PORT,
    }
    up["slots"] = list(SlotAssignments(home).specs())
    derp_map_url = _stored_derp_map_url(home)
    if derp_map_url is not None:
        up["derpMapURL"] = derp_map_url
        up["derpMapCacheDir"] = str(
            Path(up["addressFile"]).parent / "derpmap-cache"
        )
    raw_derp = environ.get(TAILCAT_DERP_ENV, "").strip()
    if raw_derp:
        try:
            derp = json.loads(raw_derp)
        except ValueError as error:
            raise ForwardingConfigurationError(
                "FORWARDING_DERP_INVALID",
                f"{TAILCAT_DERP_ENV} must be a JSON object: {error}",
            ) from error
        if not isinstance(derp, dict):
            raise ForwardingConfigurationError(
                "FORWARDING_DERP_INVALID",
                f"{TAILCAT_DERP_ENV} must be a JSON object",
            )
        up["derp"] = derp
    return {
        FORWARDING_COMMAND_ENV: json.dumps(
            [str(binary), "forward"], separators=(",", ":")
        ),
        FORWARDING_UP_ENV: json.dumps(up, separators=(",", ":")),
    }
