"""Harness- and transport-neutral seams for the MCP facade."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol, runtime_checkable

from mobe.kernel import ipc_errors


class DaemonDisconnected(ConnectionError):
    """The daemon connection ended before a request produced a response."""


class DaemonOutcomeUnknown(DaemonDisconnected):
    """A write was sent once, its answer was lost, and it was not sent again."""

    def __init__(self, method: str) -> None:
        super().__init__(
            f"{ipc_errors.SUBMIT_OUTCOME_UNKNOWN}: the answer to {method} was lost, "
            "so its outcome is unknown; it was not sent again"
        )


SESSION_SUPERSEDED_CODE = ipc_errors.SESSION_SUPERSEDED


class DaemonRequestRejected(RuntimeError):
    """A daemon returned an error envelope (as opposed to dropping the socket).

    Subclasses ``RuntimeError`` so existing broad ``except RuntimeError`` handlers
    (including the channel poll loop's daemon-contact retry) keep treating an
    envelope as a survivable failure, while callers that must branch on the
    daemon's ``code`` -- the supersede verdict in particular -- can read
    ``.code`` instead of parsing the message string.
    """

    def __init__(self, code: str, message: str, data: Any | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.detail = message
        self.data = data


@runtime_checkable
class DaemonConnection(Protocol):
    async def request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]: ...


@runtime_checkable
class DaemonConnectionFactory(Protocol):
    """Creates a short-lived daemon connection for one MCP tool call."""

    def connect(self) -> AbstractAsyncContextManager[DaemonConnection]: ...
