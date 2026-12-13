"""Recap generation wired to the daemon's existing model-gateway runtime port."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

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


def _extract_completion_text(response: Mapping[str, Any]) -> str:
    choices = response.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, Mapping):
            message = first.get("message")
            if isinstance(message, Mapping):
                content = message.get("content")
                if isinstance(content, str) and content.strip():
                    return content
            text = first.get("text")
            if isinstance(text, str) and text.strip():
                return text
    content_blocks = response.get("content")
    if isinstance(content_blocks, list):
        parts = [
            block.get("text", "")
            for block in content_blocks
            if isinstance(block, Mapping) and isinstance(block.get("text"), str)
        ]
        joined = "\n".join(part for part in parts if part.strip())
        if joined.strip():
            return joined
    raise RecapGenerationError("gateway response carried no text content")


class GatewayRecapGenerator:
    """Recap generator backed by the daemon's existing model-gateway runtime."""

    def __init__(
        self, models_for: Callable[[str, str | None], tuple[Coordinator, GatewayModels]],
    ) -> None:
        self._models_for = models_for

    def __call__(self, request: RecapGenerationRequest) -> RecapDraft:
        coordinator, models = self._models_for(request.agent_id, request.member)
        try:
            response = models.complete_chat(
                coordinator, build_recap_messages(request), model=request.config.model, temperature=0.2,
            )
        except (ModelProviderError, OSError) as error:
            raise RecapGenerationError(
                f"model completion failed: {error}"
            ) from error
        raw_text = _extract_completion_text(response)
        try:
            return parse_recap_response(
                raw_text,
                fallback_tags=request.previous_tags,
            )
        except ValueError as error:
            raise RecapGenerationError(str(error)) from error


__all__ = ["GatewayRecapGenerator", "RecapGenerationError"]
