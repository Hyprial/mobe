"""Read back every operator setting ``mobe config set`` can write (#1452).

The daemon answers ``config.get`` through ``MaintenancePort.config_get``,
implemented on the application by ``_OperatorSettingsMixin``, so the edge
handler imports no app code and the CLI only requests and renders.  Each key is read on its own with the reader that pairs with its
writer: one unreadable file marks only the keys stored in it as invalid
(value ``None``) instead of failing the whole read.  ``autoUpgrade`` and
``updateTrack`` come from the update settings the scheduler already exposes
through ``autoupdate.status``; an unparseable ``settings.json`` there reads
as disabled, so ``autoUpgrade`` checks the file itself before reporting it.
The messaging face is imported when the reminder is read: the application
imports this module, and its delivery modules must not load conversations.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from mobe.core.app.application.model_binding.configure.settings import operation_limit
from mobe.core.app.configuration.impl.forwarding_config import (
    ForwardingConfigurationError,
    forwarding_policy,
)
from mobe.core.domain.cells.kinds.org.interface import read_org_fetch_source
from mobe.kernel import DaemonRequestError, ipc_errors

OPERATOR_SETTING_KEYS = (
    "autoUpgrade",
    "updateTrack",
    "forwarding.mode",
    "org.fetchSource",
    "dispatch.reminder",
    "modelBinding.operationLimit",
)


def _auto_upgrade(home: Path, update_settings: Mapping[str, Any]) -> bool:
    path = home / "settings.json"
    if path.exists() and not isinstance(json.loads(path.read_text(encoding="utf-8")), dict):
        raise ValueError(f"cannot parse {path}: top level is not an object")
    return bool(update_settings["autoUpgradeEnabled"])


def _operation_limit(home: Path) -> int:
    limit = operation_limit(home)
    if limit is None:
        raise ValueError("invalid model binding settings")
    return limit


def _reminder(home: Path) -> str:
    from mobe.core.domain.messaging.interface import workflow_reminders

    reminders = workflow_reminders(home)
    return reminders[0] if reminders else ""


def read_operator_settings(home: Path, update_settings: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``{"settings": {key: value}, "invalid": [key, ...]}`` for ``home``."""

    home = Path(home)
    readers: dict[str, Callable[[], Any]] = {
        "autoUpgrade": lambda: _auto_upgrade(home, update_settings),
        "updateTrack": lambda: update_settings["track"],
        "forwarding.mode": lambda: forwarding_policy({}, home).mode,
        "org.fetchSource": lambda: read_org_fetch_source(home),
        "dispatch.reminder": lambda: _reminder(home),
        "modelBinding.operationLimit": lambda: _operation_limit(home),
    }
    settings: dict[str, Any] = {}
    invalid: list[str] = []
    for key in OPERATOR_SETTING_KEYS:
        try:
            settings[key] = readers[key]()
        except (OSError, ValueError, RecursionError, ForwardingConfigurationError):
            settings[key] = None
            invalid.append(key)
    return {"settings": settings, "invalid": invalid}


class _OperatorSettingsMixin:
    """``MaintenancePort.config_get`` for the daemon application."""

    mobe_home: Path
    _autoupdate: Any

    def config_get(self) -> dict[str, Any]:
        scheduler = getattr(self, "_autoupdate", None)
        if scheduler is None:
            raise DaemonRequestError(ipc_errors.DAEMON_NOT_READY, "The update scheduler is not available.")
        return read_operator_settings(self.mobe_home, scheduler.settings.read())
