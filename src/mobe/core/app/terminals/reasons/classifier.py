"""Classify hc terminal errors with packaged templates.

Sources are tried in design order: Claude hook reason, hc kind and message, then
Codex session error information. No screen text is accepted. A rule names only
wording seen in collected samples, the Codex source, Claude Code documentation,
the title of a public anthropics/claude-code issue (``hit your limit``) or
OpenAI's error code guide (``insufficient_quota``), so anything else is
``unrecognised``. The Claude hook rules are two ``StopFailure`` error types,
``authentication_failed`` and ``model_not_found``. ``rate_limit`` is not one,
since it would hide the reset time in the text, nor is ``server_error``, which
could hide "sign-in has expired" behind a 502. When any text that would be
read is longer than ``MAX_TEXT``, the result is ``unrecognised`` whatever the
code or kind says: nothing is read in part. An unusable quota resume time becomes ``quota_unknown``; no later rule is tried,
since every time rule requires quota wording.

All human-readable output goes through hiding that covers classes and hides too
much on purpose: any run of non-space characters holding an ``@`` or an encoded
one is replaced whole (so ``package@version`` goes too), as are bearer and basic
credentials, ``key=value`` and ``key: value`` secrets with up to 16 backslashes
before a quote, known key prefixes, the user part of a URL, and any run of 32 or
more token characters with a part of 16 or more that mixes letters and digits
(long hashes go too). This is best effort, not a guarantee: a short or heavily
separated random value, or a quoted address part containing a space, can remain.
Replacements can lengthen the text, so the
hiding repeats are bounded at 64000, well above what 4000 characters can grow
to; a smaller bound would split a run and leave part of it. The shown text must
not go to logs, other devices or other people without a new
decision. Hiding never changes the class, which is decided on the unhidden text.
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
MAX_TEXT = 4000
_PREDICATES = ("hook", "kind", "text", "code")
_ADDRESS = re.compile(
    r"(?i)[@\uff20\ufe6b]|%(?:25){0,4}40|\\{1,16}u(?:0040|ff20|fe6b)|&(?:commat|#0{0,4}64|#x0{0,4}40);"
)
_RUN = re.compile(r"\S{1,64000}")
_NET = re.compile(r"[A-Za-z0-9_+/=.-]{32,64000}")


def _hide_address(run: re.Match[str]) -> str:
    return "[email redacted]" if _ADDRESS.search(run[0]) else run[0]


def _hide_random(run: re.Match[str]) -> str:
    for part in re.split(r"[_+/=.-]", run[0]):
        if len(part) >= 16 and re.search("[A-Za-z]", part) and re.search("[0-9]", part):
            return "[redacted]"
    return run[0]


_REDACTIONS = (
    (re.compile(r"(://)[^/\s?#]{0,64000}@"), r"\1[redacted] "),
    (re.compile(r"""(?i)\b((?:Bearer|Basic)\s{1,64000})[^\s"']{1,64000}"""), r"\1[redacted]"),
    (
        re.compile(
            r"""(?i)((?:key|token|secret|password)\\{0,16}["']?\s{0,4}[=:]\s{0,4}\\{0,16}["']?)"""
            r"""[^\s"']{1,64000}"""
        ),
        r"\1[redacted]",
    ),
    (
        re.compile(
            r"(?<![A-Za-z0-9])(?:sk-|sk_|AIza|gh[pousr]_|github_pat_|xox[abprs]-|AKIA|eyJ)"
            r"[A-Za-z0-9_.-]{8,64000}"
        ),
        "[redacted]",
    ),
    (_RUN, _hide_address),
    (_NET, _hide_random),
)


@dataclass(frozen=True, slots=True)
class ReasonResult:
    """The selected class, optional resume instant, redacted text and deciding source."""

    reason_class: str
    resume_at: datetime | None
    text: str
    source: str


def _redact(text: str) -> str:
    if len(text) > MAX_TEXT:
        head = text[: MAX_TEXT + 1]
        cut = max(head.rfind(" "), head.rfind("\n"))
        text = head[: max(cut, 0)]
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text[:MAX_TEXT]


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
        keys = tuple(key for key in _PREDICATES if key in rule)
        if not keys or any(key not in sources for key in keys):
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
    info: object = codex_error
    message: object = ""
    if isinstance(codex_error, Mapping):
        info = codex_error.get("codex_error_info")
        message = codex_error.get("message", "")
    try:
        code = json.dumps(info) if info else ""
    except (TypeError, ValueError):
        code = ""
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
    stopped = state in {"error", "blocked"}
    raw = status.get("msg", "")
    raw = raw if isinstance(raw, str) else ""
    codex_code, codex_raw = "", ""
    if harness == "codex" and stopped:
        codex_code, codex_raw = _codex_parts(codex_error)
    kind = status.get("kind", "")
    kind = kind if isinstance(kind, str) else ""
    hook = hook_reason if harness == "claude" and isinstance(hook_reason, str) else ""
    text = raw or codex_raw
    if state not in {"error", "blocked"}:
        return ReasonResult("not-an-error", None, _redact(text), "state")
    read = (raw, kind, hook, codex_code, codex_raw)
    if harness not in SUPPORTED_HARNESSES or any(len(value) > MAX_TEXT for value in read):
        return ReasonResult("unrecognised", None, _redact(text), "none")

    rules = _rules(harness)
    matched = None
    source = "none"
    if harness == "claude":
        matched = _match(rules, {"hook": hook})
        if matched is not None:
            source = "hook"
    if matched is None:
        matched = _match(rules, {"kind": kind, "text": raw})
        if matched is not None:
            source = "status"
    if matched is None and harness == "codex":
        matched = _match(rules, {"code": codex_code, "text": codex_raw})
        if matched is not None:
            source = "codex"
    if matched is None:
        return ReasonResult("unrecognised", None, _redact(text), "none")
    reason_class, until = matched
    return _result(reason_class, until, error_time, text, source)


__all__ = ["MAX_TEXT", "ReasonResult", "classify_reason"]
