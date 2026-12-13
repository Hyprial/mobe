# Decision record (N2/N7 daemon proxy request adapter, 2026-12-12):
# - Translate typed DaemonProxy domain exceptions in core.app so the edge
#   request catalog calls a port without edge->app imports or class-name
#   inspection.
# - Raise DaemonRequestError after exiting the except block with fixed safe
#   messages so raw input, paths, and exception context are never retained.
# - Map ProxyUnavailableError and StoreUnavailable on test to SERVICE_UNAVAILABLE
#   and stale expectedRevision to PROXY_REVISION_CONFLICT with currentRevision.
"""Wire-error adapter wrapping DaemonProxy for daemon.proxy.* request handlers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mobe.kernel import DaemonRequestError, ipc_errors

from . import DaemonProxy
from .policy import ProxyUnavailableError
from .store import MAX_REVISION, OutcomeUnknown, RevisionConflict, StoreUnavailable


def _revision_conflict(error: RevisionConflict) -> tuple[str, str, dict[str, int] | None]:
    rev = error.current_revision
    if type(rev) is int and 0 <= rev < MAX_REVISION:
        return (
            ipc_errors.PROXY_REVISION_CONFLICT,
            "Daemon proxy settings changed. Reload and try again.",
            {"currentRevision": rev},
        )
    return ipc_errors.DAEMON_ERROR, "Daemon proxy operation failed.", None


class DaemonProxyRequests:
    """Adapter exposing DaemonProxy get/set/test with typed wire-error translation."""

    def __init__(self, proxy: DaemonProxy, *, network_isolated: Callable[[], bool]) -> None:
        self._proxy = proxy
        self._network_isolated = network_isolated

    def get(self) -> dict[str, Any]:
        """Read saved proxy settings and resolved source."""
        try:
            return self._proxy.read_settings()
        except StoreUnavailable:
            code, message = (
                ipc_errors.SERVICE_UNAVAILABLE,
                "Daemon proxy settings are unavailable.",
            )
        except Exception:
            code, message = ipc_errors.DAEMON_ERROR, "Daemon proxy operation failed."
        raise DaemonRequestError(code, message)

    def set(
        self,
        *,
        expected_revision: int,
        mode: str,
        no_proxy: list[str],
        endpoint: str | None = None,
    ) -> dict[str, Any]:
        """Replace saved proxy settings with optimistic revision checking."""
        data: dict[str, int] | None = None
        try:
            return self._proxy.set(
                expected_revision=expected_revision,
                mode=mode,
                no_proxy=no_proxy,
                endpoint=endpoint,
            )
        except RevisionConflict as error:
            code, message, data = _revision_conflict(error)
        except ValueError:
            code, message = ipc_errors.INVALID_ARGUMENT, "Invalid daemon proxy settings."
        except StoreUnavailable:
            code, message = (
                ipc_errors.SERVICE_UNAVAILABLE,
                "Daemon proxy settings are unavailable.",
            )
        except OutcomeUnknown:
            code = ipc_errors.SUBMIT_OUTCOME_UNKNOWN
            message = (
                "The daemon could not confirm the change. Reload settings before retrying."
            )
        except Exception:
            code, message = ipc_errors.DAEMON_ERROR, "Daemon proxy operation failed."
        raise DaemonRequestError(code, message, data)

    def test(self, *, expected_revision: int) -> dict[str, Any]:
        """Run a bounded link test against the saved daemon proxy revision."""
        if self._network_isolated():
            raise DaemonRequestError(
                ipc_errors.SERVICE_UNAVAILABLE,
                "Public link tests are disabled in network isolation.",
            )
        data: dict[str, int] | None = None
        try:
            return self._proxy.test(expected_revision=expected_revision)
        except RevisionConflict as error:
            code, message, data = _revision_conflict(error)
        except ProxyUnavailableError:
            code, message = (
                ipc_errors.SERVICE_UNAVAILABLE,
                "Daemon proxy test is unavailable.",
            )
        except StoreUnavailable:
            code, message = (
                ipc_errors.SERVICE_UNAVAILABLE,
                "Daemon proxy settings are unavailable.",
            )
        except Exception:
            code, message = ipc_errors.DAEMON_ERROR, "Daemon proxy operation failed."
        raise DaemonRequestError(code, message, data)


__all__ = ["DaemonProxyRequests"]
