"""Daemon-owned proxy preferences and immutable per-operation routing decisions."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .policy import ProxySnapshot, ProxyUnavailableError, normalize, resolve
from .store import OutcomeUnknown, ProxyStore, RevisionConflict, StoreUnavailable

__all__ = [
    "DaemonProxy",
    "OutcomeUnknown",
    "ProxySnapshot",
    "ProxyUnavailableError",
    "RevisionConflict",
    "StoreUnavailable",
]


class DaemonProxy:
    """One private configuration per home, with no shared process environment writes."""

    def __init__(
        self,
        home: Path,
        *,
        environ: Mapping[str, str],
        system: Callable[[], Mapping[str, str]],
    ) -> None:
        self._store = ProxyStore(home, normalize=normalize)
        self._environ = environ
        self._system = system

    def _resolve(self, record: dict[str, Any]) -> ProxySnapshot:
        return resolve(
            record["mode"],
            record.get("endpoint"),
            record["noProxy"],
            environ=self._environ,
            system=self._system,
        )

    def _project(self, record: dict[str, Any]) -> dict[str, Any]:
        result = {
            "revision": record["revision"],
            "mode": record["mode"],
            "noProxy": record["noProxy"],
            "source": self._resolve(record).source,
        }
        if "endpoint" in record:
            result["endpoint"] = record["endpoint"]
        return result

    def read_settings(self) -> dict[str, Any]:
        """Read saved settings with only the selected source of the effective proxy."""
        return self._project(self._store.read())

    def set(
        self, *, expected_revision: int, mode: str, no_proxy: list[str], endpoint: str | None = None
    ) -> dict[str, Any]:
        """Return the committed revision without racing a subsequent settings edit."""
        saved = self._store.set(
            expected_revision=expected_revision, mode=mode, endpoint=endpoint, no_proxy=no_proxy
        )
        return self._project(saved)

    def snapshot(self, *, expected_revision: int | None = None) -> ProxySnapshot:
        """Resolve the saved policy once for a new operation or child launch."""
        settings = self._store.read()
        if expected_revision is not None and settings["revision"] != expected_revision:
            raise RevisionConflict(settings["revision"])
        return self._resolve(settings)
