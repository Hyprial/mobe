"""Recap generation wired to the daemon's existing model-gateway runtime port."""

from __future__ import annotations

from collections.abc import Callable

from mobe.core.runtime.agent.interface import Coordinator, GatewayModels
from mobe.core.runtime.ports import ModelProviderError

from .contracts import (
    RecapDraft,
    RecapGenerationRequest,
    SessionPluginTransientError,
)
from .recap.prompt import build_recap_messages, parse_recap_response


class RecapGenerationError(SessionPluginTransientError):
    """Raised when a recap generation request fails or yields unusable output."""


class GatewayRecapGenerator:
    """Recap generator backed by the daemon's existing model-gateway runtime."""

    def __init__(
        self, models_for: Callable[[str, str | None], tuple[Coordinator, GatewayModels]],
    ) -> None:
        self._models_for = models_for

    def __call__(self, request: RecapGenerationRequest) -> RecapDraft | None:
        coordinator, models = self._models_for(request.agent_id, request.member)
        try:
            response = models.complete_chat(
                coordinator, build_recap_messages(request), temperature=0.2,
            )
        except (ModelProviderError, OSError) as error:
            raise RecapGenerationError(
                f"model completion failed: {error}"
            ) from error
        if response is None:
            return None
        try:
            return parse_recap_response(
                response.text,
                fallback_tags=request.previous_tags,
            )
        except ValueError as error:
            raise RecapGenerationError(str(error)) from error


__all__ = ["GatewayRecapGenerator", "RecapGenerationError"]
