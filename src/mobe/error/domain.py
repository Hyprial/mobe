"""Domain command error shared across core layers."""

from __future__ import annotations


class DomainCommandError(RuntimeError):
    """A typed domain command was rejected or did not settle in budget.

    ``deferred_start`` names the wait of a start that goes on by itself.
    """

    def __init__(self, code: str, detail: str, *, deferred_start: str | None = None) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.deferred_start = deferred_start


__all__ = ["DomainCommandError"]
