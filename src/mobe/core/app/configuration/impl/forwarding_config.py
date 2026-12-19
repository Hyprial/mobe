"""Build non-secret daemon environment for the Tailcat forwarding sidecar."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from mobe.kernel import (
    DEFAULT_PEER_PORT as DEFAULT_PEER_PORT,
    FORWARDING_COMMAND_ENV as FORWARDING_COMMAND_ENV,
    FORWARDING_SETTINGS_KEY as FORWARDING_SETTINGS_KEY,
    FORWARDING_TARGET_ENV as FORWARDING_TARGET_ENV,
    FORWARDING_UP_ENV as FORWARDING_UP_ENV,
    ForwardingConfigurationError as ForwardingConfigurationError,
    TAILCAT_DERP_ENV as TAILCAT_DERP_ENV,
)

FORWARDING_MODE_ENV = "MOBE_FORWARDING"
FORWARDING_MODES = ("off", "auto", "on")
FORWARDING_DEFAULT_MODE = "auto"


def managed_inbound_target_from_listener(listener: str) -> str:
    """Validate a managed zenoh listener and return its sidecar target."""

    from mobe.core.edge.services.forwarding.policy import (
        ForwardingSidecarError,
        inbound_target_from_listener,
        validate_managed_inbound_target,
    )

    try:
        return validate_managed_inbound_target(inbound_target_from_listener(listener))
    except ForwardingSidecarError as error:
        raise ForwardingConfigurationError(
            "FORWARDING_TARGET_INVALID", str(error)
        ) from error


def daemon_forwarding_environment(
    mobe_home: Path,
    environ: Mapping[str, str],
    *,
    node_id: str,
) -> dict[str, str]:
    """Return managed v7 sidecar launch variables, or none when not configured.

    The sidecar binary is the installed ``mobe-tailcat`` (located via
    ``MOBE_TAILCAT_BINARY`` or ``$MOBE_HOME/bin``); the device key and
    its published record must already exist (login ensures them).  Nothing
    here joins, downloads or generates anything.
    """

    if not environ.get(FORWARDING_TARGET_ENV, "").strip():
        return {}
    from mobe.core.edge.adapters.transport.network.interface import (
        TailcatSidecarError,
        locate_tailcat_sidecar,
    )
    from mobe.core.edge.services.tailnet import (
        daemon_forwarding_environment as _build_forwarding_environment,
    )

    return _build_forwarding_environment(
        mobe_home,
        environ,
        node_id=node_id,
        locate_sidecar=locate_tailcat_sidecar,
        sidecar_error=TailcatSidecarError,
    )


@dataclass(frozen=True, slots=True)
class ForwardingPolicy:
    """The effective forwarding switch and where it came from."""

    mode: str
    source: str

    def to_json(self) -> dict[str, str]:
        return {"mode": self.mode, "source": self.source}


def forwarding_policy(
    environ: Mapping[str, str], mobe_home: Path | None = None
) -> ForwardingPolicy:
    """``MOBE_FORWARDING=off|auto|on``, else ``settings.json``, else the default.

    ``off`` suppresses every forwarding source, including explicit and
    generated variables, so it is a durable rollback. ``auto`` enables
    forwarding for a device-ready home with a locatable sidecar and stays
    off (with a visible reason) otherwise; ``on`` is the same but refuses to
    start when the home is not eligible. An unknown value is an error.
    """

    raw = environ.get(FORWARDING_MODE_ENV, "").strip().lower()
    if raw:
        return ForwardingPolicy(_checked_mode(raw, FORWARDING_MODE_ENV), "env")
    if mobe_home is not None:
        stored = _stored_mode(Path(mobe_home) / "settings.json")
        if stored is not None:
            return ForwardingPolicy(stored, "settings")
    return ForwardingPolicy(FORWARDING_DEFAULT_MODE, "default")


def _checked_mode(raw: str, where: str) -> str:
    if raw not in FORWARDING_MODES:
        raise ForwardingConfigurationError(
            "FORWARDING_MODE_INVALID",
            f"{where} must be one of {', '.join(FORWARDING_MODES)}; got {raw!r}",
        )
    return raw


def _stored_mode(path: Path) -> str | None:
    """``forwarding.mode`` from settings.json, or None when unset.

    A settings file that exists but does not parse is an error rather than
    "unset": silently falling back to ``auto`` would undo an operator's
    ``off`` precisely when their file is damaged.
    """

    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ForwardingConfigurationError(
            "FORWARDING_SETTINGS_INVALID", f"cannot parse {path}: {error}"
        ) from error
    section = record.get(FORWARDING_SETTINGS_KEY) if isinstance(record, dict) else None
    if section is None:
        return None
    mode = section.get("mode") if isinstance(section, dict) else None
    if isinstance(section, dict) and mode is None:
        return None
    if not isinstance(mode, str):
        raise ForwardingConfigurationError(
            "FORWARDING_SETTINGS_INVALID",
            f"{path}: {FORWARDING_SETTINGS_KEY}.mode must be one of "
            f"{', '.join(FORWARDING_MODES)}",
        )
    return _checked_mode(mode.strip().lower(), f"{path}: {FORWARDING_SETTINGS_KEY}.mode")


def write_forwarding_mode(mode: str, mobe_home: Path) -> Path:
    """Persist ``forwarding.mode`` and return the file written.

    Read-modify-write like ``updates.write_auto_upgrade``: every unrelated
    key survives, an unparseable file is refused rather than clobbered, and
    the file is replaced atomically. Takes effect on the next daemon start.
    """

    checked = _checked_mode(mode.strip().lower(), f"{FORWARDING_SETTINGS_KEY}.mode")
    path = Path(mobe_home) / "settings.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        record = {}
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot parse {path}: {error}") from error
    if not isinstance(record, dict):
        raise ValueError(f"cannot parse {path}: top level is not an object")
    section = record.get(FORWARDING_SETTINGS_KEY)
    section = dict(section) if isinstance(section, dict) else {}
    section["mode"] = checked
    record[FORWARDING_SETTINGS_KEY] = section
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    staging.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    os.replace(staging, path)
    return path


@dataclass(frozen=True, slots=True)
class AutomaticForwarding:
    """An eligible home: everything but the inbound port, which is only
    certain once this daemon's own listener has bound it."""

    mobe_home: Path
    binary: Path
    node_id: str

    def environment(self, target: str) -> dict[str, str]:
        from mobe.core.edge.adapters.transport.network.tailcat import BINARY_ENV

        return daemon_forwarding_environment(
            self.mobe_home,
            {
                BINARY_ENV: str(self.binary),
                FORWARDING_TARGET_ENV: target,
            },
            node_id=self.node_id,
        )


def automatic_forwarding(
    mobe_home: Path, environ: Mapping[str, str], *, node_id: str
) -> tuple[AutomaticForwarding | None, str | None]:
    """``(plan, None)`` for a device-ready home, else ``(None, reason)``.

    Eligible means: the device key and its published :class:`DeviceRecord`
    exist (login ensured them) and the Tailcat sidecar is locatable
    (``MOBE_TAILCAT_BINARY`` or ``$MOBE_HOME/bin``).  Nothing here
    joins, downloads or starts anything.
    """

    from mobe.identity import device_key_path, read_device_record
    from mobe.core.edge.adapters.transport.network.tailcat import TailcatSidecarError, locate_tailcat_sidecar

    home = Path(mobe_home)
    if not device_key_path(home).is_file():
        return None, "DEVICE_KEY_MISSING"
    if read_device_record(home) is None:
        return None, "DEVICE_RECORD_MISSING"
    try:
        binary = locate_tailcat_sidecar(home, environ)
    except TailcatSidecarError as error:
        return None, error.code or "SIDECAR_MISSING"
    return AutomaticForwarding(home, binary, node_id), None
