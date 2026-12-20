"""Typed fake base class for edge.api RoutinePort tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeRoutinePort:
    """Typed test double base implementing RoutinePort with NotImplementedError defaults."""

    owner: str = "owner"

    def routine_add(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("routine_add")

    def routine_list(
        self, params: Mapping[str, Any], routine_caller: str
    ) -> Any:
        raise NotImplementedError("routine_list")

    def routine_status(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("routine_status")

    def routine_audit(self) -> Any:
        raise NotImplementedError("routine_audit")

    def routine_remove(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("routine_remove")

    def routine_set(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("routine_set")

    def routine_pause(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("routine_pause")

    def routine_resume(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("routine_resume")

    def routine_actor_key(self, value: str) -> tuple[str, str]:
        raise NotImplementedError("routine_actor_key")

    def routine_caller_is(self, caller: str, *principals: object) -> bool:
        raise NotImplementedError("routine_caller_is")

    def routines_bound_to(self, actor: str) -> list[dict[str, object]]:
        raise NotImplementedError("routines_bound_to")

    def routine_service_status(self, name: object) -> dict[str, Any] | None:
        raise NotImplementedError("routine_service_status")

    def load_routine_text(self, text: str, *, label: str = "routine") -> Any:
        raise NotImplementedError("load_routine_text")


__all__ = ["FakeRoutinePort"]
