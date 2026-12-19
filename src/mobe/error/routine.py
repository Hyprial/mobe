"""Routine port error types shared across core layers."""

from __future__ import annotations

from typing import Any

from mobe.error import codes


class RoutinePortError(RuntimeError):
    """Port translation of a routine service/coordinator failure."""

    def __init__(self, code: str, detail: str, data: Any = None) -> None:
        super().__init__(detail)
        self.code = code
        self.data = data


class RoutineSchemaPortError(RoutinePortError):
    """Port translation of a routine schema validation failure."""


class RoutinePortTimeout(RoutinePortError):
    """An accepted routine operation did not settle inside its wait."""

    def __init__(self, operation_id: str) -> None:
        super().__init__(
            codes.ROUTINE_UNAVAILABLE,
            f"routine operation {operation_id} remains accepted",
        )
        self.operation_id = operation_id


__all__ = [
    "RoutinePortError",
    "RoutinePortTimeout",
    "RoutineSchemaPortError",
]
