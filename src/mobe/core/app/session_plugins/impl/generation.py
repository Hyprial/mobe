"""Recap generation wired to the daemon's existing model-gateway runtime port."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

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
        self,
        *,
        model_gateway: Any,
        resolve_agent_model: Callable[[str], str | None] | None = None,
        temperature: float = 0.2,
    ) -> None:
        self._model_gateway = model_gateway
        self._resolve_agent_model = resolve_agent_model
        self._temperature = temperature

    def __call__(self, request: RecapGenerationRequest) -> RecapDraft:
        model_id = self._select_model(request)
        messages = build_recap_messages(request)
        try:
            response = self._model_gateway.complete_chat(
                model_id,
                messages,
                temperature=self._temperature,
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

    def _select_model(self, request: RecapGenerationRequest) -> str:
        if request.config.model:
            return request.config.model
        if self._resolve_agent_model is not None:
            try:
                bound = self._resolve_agent_model(request.agent_id)
            except Exception:
                bound = None
            if isinstance(bound, str) and bound.strip():
                return bound.strip()
        raise RecapGenerationError(
            "no configured or agent model available for recap generation"
        )


__all__ = ["GatewayRecapGenerator", "RecapGenerationError"]
