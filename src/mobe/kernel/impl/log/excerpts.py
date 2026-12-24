"""Bounded, redacted text excerpts for turn records and command errors."""

from __future__ import annotations

import re

TURN_EXCERPT_CHARS = 1_000

_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret)"
    r"\s*[:=]\s*([^\s,;]+)"
)
_BEARER_TOKEN = re.compile(
    r"(?i)\b((?:authorization\s*:\s*)?bearer\s+)([^\s,;]+)"
)
_KNOWN_TOKEN = re.compile(
    r"(?i)\b(?:"
    r"sk-[A-Za-z0-9_-]{8,}|"
    r"ghp_[A-Za-z0-9_-]{6,}|"
    r"github_pat_[A-Za-z0-9_-]{6,}|"
    r"xoxb-[A-Za-z0-9_-]{6,}|"
    r"AKIA[A-Z0-9]{16}"
    r")\b"
)
_ABSOLUTE_PATH = re.compile(
    r"(?<![\w:])(?:/[A-Za-z0-9._~!$&'()*+,;=:@%/-]+|[A-Za-z]:\\[^\s]+)"
)


def redact_turn_excerpt(
    value: str, *, enforce_output_bound: bool = True
) -> str:
    """Apply the existing neutral turn-record redaction and size bound."""

    excerpt = value[:TURN_EXCERPT_CHARS]
    excerpt = _BEARER_TOKEN.sub(
        lambda match: f"{match.group(1)}<redacted>", excerpt
    )
    excerpt = _KNOWN_TOKEN.sub("<redacted>", excerpt)
    excerpt = _SECRET_ASSIGNMENT.sub(
        lambda match: f"{match.group(1)}=<redacted>", excerpt
    )
    excerpt = _ABSOLUTE_PATH.sub("<path>", excerpt)
    return excerpt[:TURN_EXCERPT_CHARS] if enforce_output_bound else excerpt


__all__ = ["TURN_EXCERPT_CHARS", "redact_turn_excerpt"]
