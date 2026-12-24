"""Domain command error shared across core layers."""

from __future__ import annotations


class DomainCommandError(RuntimeError):
    """A typed domain command was rejected or did not settle in budget."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class DaemonRestartRequiredError(RuntimeError):
    """The running daemon is older than the CLI and refused the new request schema."""


__all__ = ["DaemonRestartRequiredError", "DomainCommandError"]
