"""The human view of ``mobe doctor``: one verdict line, then only what needs a step.

Issue #1454 (F6): the generic renderer printed every check with its metrics,
so the one failing row and its fix were buried in about 150 lines.  The view
leads with the counts, lists failed, unknown and warning rows with their next
command, and folds passing rows into the count.  Under ``--fix`` the passing
rows are listed too, so a row the fix repaired still shows what it did.
``--json`` is unchanged and still carries every row and metric.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_ORDER = (("fail", "FAIL"), ("unknown", "UNKNOWN"), ("warn", "WARN"))
_COUNT_WORDS = (("fail", "failed"), ("unknown", "could not be checked"), ("warn", "warning"))


def _verdict(summary: Mapping[str, Any], total: int) -> str:
    if total and summary.get("ok", 0) == total:
        return f"mobe doctor: all {total} checks passed."
    parts = [
        f"{summary.get(status, 0)} {word}"
        for status, word in _COUNT_WORDS
        if summary.get(status, 0)
    ]
    parts.append(f"{summary.get('ok', 0)} ok")
    return "mobe doctor: " + ", ".join(parts) + "."


def _row(check: Mapping[str, Any], label: str) -> list[str]:
    lines = [f"{label:<7} {check.get('name')}: {check.get('detail') or ''}".rstrip()]
    action = check.get("action")
    if isinstance(action, Mapping) and action.get("command"):
        description = action.get("description")
        suffix = f"  ({description})" if description else ""
        lines.append(f"{'':<7} next: {action['command']}{suffix}")
    return lines


def render_doctor(data: Mapping[str, Any], *, list_passing: bool = False) -> str:
    """Counts first, then each row that is not ok with its next command."""

    checks = [item for item in data.get("checks") or () if isinstance(item, Mapping)]
    summary = data.get("summary")
    if not isinstance(summary, Mapping):
        summary = {}
    lines = [_verdict(summary, len(checks))]
    for status, label in _ORDER:
        for check in checks:
            if check.get("status") == status:
                lines.extend(_row(check, label))
    if list_passing:
        for check in checks:
            if check.get("status") == "ok":
                lines.extend(_row(check, "ok"))
    lines.append("Details: mobe doctor --json")
    return "\n".join(lines)
