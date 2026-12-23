"""Typed fake base class for edge.api UserAccountPort tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeUserAccountPort:
    """Typed test double base implementing UserAccountPort with NotImplementedError defaults."""

    def preauthorize_user_key(
        self, method: str, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
    ) -> None:
        raise NotImplementedError("preauthorize_user_key")

    def dispatch_user_key(
        self, method: str, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("dispatch_user_key")

    def owner_user_profile(self, params: Mapping[str, Any], origin: str | None) -> Any:
        raise NotImplementedError("owner_user_profile")
