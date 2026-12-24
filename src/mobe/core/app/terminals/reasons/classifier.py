"""Classify hc terminal errors with packaged templates.

Sources are tried in design order: Claude hook reason, hc kind and message, then
Codex session error fields. No screen text is accepted. All human-readable output
is redacted, and an unusable quota resume time becomes ``quota_unknown``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from importlib.resources import files

from .resume import parse_resume_time


SUPPORTED_HARNESSES = frozenset({"agy", "claude", "codex", "pi"})
_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*")


@dataclass(frozen=True, slots=True)
class ReasonResult:
    """The selected class, optional resume instant, redacted text and deciding source."""

    reason_class: str
    resume_at: datetime | None
    text: str
    source: str


def _redact(text: str) -> str:
    return _EMAIL.sub("[email redacted]", text)


@lru_cache(maxsize=len(SUPPORTED_HARNESSES))
def _rules(harness: str) -> tuple[Mapping[str, str], ...]:
    resource = files(__package__).joinpath("templates", f"{harness}.json")
    document = json.loads(resource.read_text(encoding="utf-8"))
    return tuple(document["rules"])


def _match(
    rules: tuple[Mapping[str, str], ...],
    sources: Mapping[str, str],
) -> tuple[str, str | None] | None:
    for rule in rules:
        keys = tuple(key for key in sources if key in rule)
        if not keys or len(keys) != len(rule) - 1:
            continue
        matches = {}
        for key in keys:
            match = re.search(rule[key], sources[key])
            if match is None:
                break
            matches[key] = match
        else:
            until = next(
                (
                    value
                    for match in matches.values()
                    for value in match.groupdict().values()
                    if value
                ),
                None,
            )
            return rule["class"], until
    return None


def _codex_parts(codex_error: Mapping[str, object] | str | None) -> tuple[str, str]:
    if not codex_error:
        return "", ""
    try:
        code = json.dumps(codex_error)
    except (TypeError, ValueError):
        code = ""
    message = codex_error.get("message", "") if isinstance(codex_error, Mapping) else ""
    return code, message if isinstance(message, str) else ""


def _result(
    reason_class: str,
    until: str | None,
    error_time: datetime,
    text: str,
    source: str,
) -> ReasonResult:
    resume_at = parse_resume_time(until, error_time) if reason_class == "quota_until" else None
    if reason_class == "quota_until" and resume_at is None:
        reason_class = "quota_unknown"
    return ReasonResult(reason_class, resume_at, _redact(text), source)


def classify_reason(
    harness: str,
    status: Mapping[str, object],
    error_time: datetime,
    *,
    hook_reason: str | None = None,
    codex_error: Mapping[str, object] | str | None = None,
) -> ReasonResult:
    """Return a reason without consulting the clock, screen text or external state."""

    state = status.get("state")
    kind = status.get("kind", "")
    message = status.get("msg", "")
    kind = kind if isinstance(kind, str) else ""
    message = message if isinstance(message, str) else ""
    codex_code, codex_message = _codex_parts(codex_error)
    text = message or codex_message
    if state not in {"error", "blocked"}:
        return ReasonResult("not-an-error", None, _redact(text), "state")
    if harness not in SUPPORTED_HARNESSES:
        return ReasonResult("unrecognised", None, _redact(text), "none")

    rules = _rules(harness)
    matched = None
    source = "none"
    if harness == "claude":
        matched = _match(rules, {"hook": hook_reason or ""})
        if matched is not None:
            source = "hook"
    if matched is None:
        matched = _match(rules, {"kind": kind, "text": message})
        if matched is not None:
            source = "status"
    if matched is None and harness == "codex":
        matched = _match(rules, {"code": codex_code, "text": codex_message})
        if matched is not None:
            source = "codex"
    if matched is None:
        return ReasonResult("unrecognised", None, _redact(text), "none")
    reason_class, until = matched
    return _result(reason_class, until, error_time, text, source)


__all__ = ["ReasonResult", "classify_reason"]
