"""Runtime-data settings reader for session plugins."""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .contracts import SessionPluginConfig

SETTINGS_KEY = "sessionPlugins"
DEFAULT_MAX_INPUT_MESSAGES = 40
MAX_INPUT_MESSAGES_CAP = 200
_KNOWN_FIELDS = frozenset(
    {"enabled", "minTurns", "minMessages", "minIntervalSeconds", "model", "maxInputMessages"}
)


def _pos_int(value: object, default: int, *, upper: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return default
    return min(value, upper) if upper is not None else value


def _non_neg_float(value: object, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    result = float(value)
    return result if result >= 0.0 else default


def _parse_plugin_config(raw: object) -> SessionPluginConfig:
    if not isinstance(raw, Mapping):
        return SessionPluginConfig()
    enabled, model = raw.get("enabled"), raw.get("model")
    extra = {k: v for k, v in raw.items() if isinstance(k, str) and k not in _KNOWN_FIELDS}
    return SessionPluginConfig(
        enabled=enabled if isinstance(enabled, bool) else True,
        min_turns=_pos_int(raw.get("minTurns"), 1),
        min_messages=_pos_int(raw.get("minMessages"), 1),
        min_interval_seconds=_non_neg_float(raw.get("minIntervalSeconds"), 0.0),
        model=model.strip() if isinstance(model, str) and model.strip() else None,
        max_input_messages=_pos_int(raw.get("maxInputMessages"), DEFAULT_MAX_INPUT_MESSAGES, upper=MAX_INPUT_MESSAGES_CAP),
        extra=MappingProxyType(extra),
    )


def _load_section(path: Path) -> Mapping[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return MappingProxyType({})
    section = doc.get(SETTINGS_KEY) if isinstance(doc, Mapping) else None
    return MappingProxyType(dict(section)) if isinstance(section, Mapping) else MappingProxyType({})


def read_session_plugin_config(mobe_home: Path, plugin_name: str) -> SessionPluginConfig:
    return _parse_plugin_config(_load_section(Path(mobe_home) / "settings.json").get(plugin_name))


class SessionPluginConfigReader:
    """Mtime-cached runtime settings reader for session plugins."""

    def __init__(self, mobe_home: Path) -> None:
        self._path = Path(mobe_home) / "settings.json"
        self._lock = threading.Lock()
        self._sig: tuple[int, int] | None = None
        self._section: Mapping[str, Any] = MappingProxyType({})

    def __call__(self, plugin_name: str) -> SessionPluginConfig:
        try:
            st = self._path.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            with self._lock:
                self._sig, self._section = None, MappingProxyType({})
            return SessionPluginConfig()
        with self._lock:
            if self._sig == sig:
                return _parse_plugin_config(self._section.get(plugin_name))
        section = _load_section(self._path)
        with self._lock:
            self._sig, self._section = sig, section
        return _parse_plugin_config(section.get(plugin_name))


__all__ = [
    "DEFAULT_MAX_INPUT_MESSAGES", "MAX_INPUT_MESSAGES_CAP", "SETTINGS_KEY",
    "SessionPluginConfigReader", "read_session_plugin_config",
]
