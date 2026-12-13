"""Prompt construction and response parsing for incremental conversation recaps."""

from __future__ import annotations

import json
from collections.abc import Sequence

from mobe.core.runtime.ports import ChatSpeaker, ChatTurn

from ..contracts import RecapDraft, RecapGenerationRequest

MAX_TAGS = 8
MAX_TAG_CHARS = 32
MAX_MESSAGE_CHARS = 2_000
MAX_PREVIOUS_BODY_CHARS = 4_000

_SYSTEM_PROMPT = (
    "You maintain a concise, accurate conversation recap for one agent in one conversation. "
    "Combine the previous recap (if any) with the newly arrived visible messages into an updated "
    "recap covering decisions, progress, and open questions. Do not invent facts or include "
    "tool noise. Return JSON with keys \"body\" (non-empty string) and \"tags\" (array of short "
    "lowercase topic tags, optional)."
)


def _normalize_tags(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    seen: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        cleaned = " ".join(item.strip().split())[:MAX_TAG_CHARS]
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
            if len(seen) >= MAX_TAGS:
                break
    return tuple(seen)


def build_recap_messages(request: RecapGenerationRequest) -> list[ChatTurn]:
    """Render chat messages for an incremental recap update."""

    sections: list[str] = []
    if request.previous_body:
        previous = request.previous_body.strip()[:MAX_PREVIOUS_BODY_CHARS]
        sections.append(f"Previous recap:\n{previous}")
        if request.previous_tags:
            sections.append(f"Previous tags: {', '.join(request.previous_tags)}")
    else:
        sections.append("Previous recap: (none)")

    lines = [
        f"- {message.author}: {message.body.strip()[:MAX_MESSAGE_CHARS]}"
        for message in request.new_messages
    ]
    sections.append("New visible messages:\n" + "\n".join(lines))
    return [
        ChatTurn(ChatSpeaker.SYSTEM, _SYSTEM_PROMPT),
        ChatTurn(ChatSpeaker.USER, "\n\n".join(sections)),
    ]


def parse_recap_response(
    raw_text: str,
    *,
    fallback_tags: tuple[str, ...] = (),
) -> RecapDraft:
    """Parse a model completion into a validated :class:`RecapDraft`."""

    text = raw_text.strip()
    if not text:
        raise ValueError("recap response is empty")
    candidate = text
    if candidate.startswith("```"):
        lines = candidate.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            candidate = "\n".join(lines[1:-1]).strip()
    if candidate.startswith("{"):
        try:
            parsed = json.loads(candidate)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            body = parsed.get("body")
            if isinstance(body, str) and body.strip():
                tags = (
                    _normalize_tags(parsed.get("tags"))
                    if "tags" in parsed
                    else _normalize_tags(fallback_tags)
                )
                return RecapDraft(body=body.strip(), tags=tags)
    return RecapDraft(body=text, tags=_normalize_tags(fallback_tags))


__all__ = [
    "MAX_MESSAGE_CHARS",
    "MAX_PREVIOUS_BODY_CHARS",
    "MAX_TAGS",
    "MAX_TAG_CHARS",
    "build_recap_messages",
    "parse_recap_response",
]
