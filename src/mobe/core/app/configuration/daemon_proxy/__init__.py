"""Daemon-owned proxy preferences and immutable per-operation routing decisions."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import os
from pathlib import Path
import socket
from typing import Any

from mobe.kernel import manysys

from .policy import ProxySnapshot, ProxyUnavailableError, normalize, resolve
from .store import OutcomeUnknown, ProxyStore, RevisionConflict, StoreUnavailable
from .transport import DaemonProxyHandler, DaemonProxyTransportError, proxy_handler

__all__ = [
    "DaemonProxy",
    "DaemonProxyHandler",
    "DaemonProxyTransportError",
    "OutcomeUnknown",
    "ProxySnapshot",
    "ProxyUnavailableError",
    "RevisionConflict",
    "StoreUnavailable",
    "handler_for_snapshot",
]


def _local_addresses(host: str) -> tuple[str, ...]:
    answers = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return tuple(dict.fromkeys(address[0] for *_, address in answers))


def handler_for_snapshot(snapshot: ProxySnapshot) -> DaemonProxyHandler:
    """Apply the same local-address checks to saved and projected snapshots."""
    return proxy_handler(snapshot, resolver=_local_addresses)


class DaemonProxy:
    """One private configuration per home, with no shared process environment writes."""

    def __init__(
        self,
        home: Path,
        *,
        environ: Mapping[str, str],
        system: Callable[[], Mapping[str, str]],
    ) -> None:
        self._home = Path(home)
        self._store = ProxyStore(self._home, normalize=normalize)
        self._environ = environ
        self._system = system

    @classmethod
    def for_home(cls, home: Path, *, environ: Mapping[str, str] | None = None) -> DaemonProxy:
        """Bind only this home and the daemon's launch environment."""
        return cls(
            home, environ=os.environ if environ is None else environ,
            system=manysys.system_proxy_settings,
        )

    def handler(
        self, *, expected_revision: int | None = None, override: str | None = None,
    ) -> DaemonProxyHandler:
        """Pin one effective route for the lifetime of an HTTP opener."""
        return handler_for_snapshot(
            self.snapshot(expected_revision=expected_revision, override=override)
        )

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

    def snapshot(
        self, *, expected_revision: int | None = None, override: str | None = None,
    ) -> ProxySnapshot:
        """Resolve the saved policy once for a new operation or child launch."""
        settings = self._store.read()
        if expected_revision is not None and settings["revision"] != expected_revision:
            raise RevisionConflict(settings["revision"])
        if override is not None:
            direct = override == "direct"
            try:
                return resolve(
                    "off" if direct else "custom", None if direct else override,
                    settings["noProxy"], environ={},
                )
            except ValueError:
                raise ProxyUnavailableError("invalid task proxy") from None
        return self._resolve(settings)

    def test(self, *, expected_revision: int) -> dict[str, Any]:
        """Probe direct and selected routes once for the saved revision."""
        from . import probe

        revision = probe.validate_expected_revision(expected_revision)
        snapshot = self.snapshot(expected_revision=revision)
        return probe.run_link_test(self._home, revision=revision, snapshot=snapshot)
