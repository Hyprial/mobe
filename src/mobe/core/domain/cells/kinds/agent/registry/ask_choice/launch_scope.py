"""The folder and the permissions of one member launch, as the user agreed to them.

Decision record (hc-only step 2, #2463, t1rd 2026-12-24):
- "Do not ask" holds for the folder and the permissions the user agreed to.  The
  member asks again when the folder is another one or a permission is wider, and
  never because of the model, a name, a prompt or something narrower.
- ``PERMISSION_OPTIONS`` is the one list of start options that carry permission,
  with the rule that says when one is wider.  ``NO_PERMISSION_OPTIONS`` holds every
  other option the validators in ``launch_spec/args.py`` accept.  A test compares
  both with the validators, and an option on neither list makes the member ask.
- Rules: ``ADDS``, a value that was not there is wider; ``LIMITS``, a value that is
  gone is wider; ``DIFFERS``, the values have no order, so any difference is wider;
  a tuple names the values from narrow to wide.
- A ranked option counts with the value the launch really uses, so leaving it out
  and typing the default are the same.  Without a typed sandbox that is
  ``workspace-write``, or no sandbox for ``full_access``.
- The folder is compared after links are followed.  A subfolder is another folder,
  because it can have project settings of its own.
- An option value may hold a secret, so only a digest of each value is kept.  The
  ranked values are fixed words and the folder is kept as it is.
- Agy is missing, because no agy terminal can run without asking.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from mobe.kernel import validate_harness_launch_args

ADDS, LIMITS, DIFFERS = "adds", "limits", "differs"
PERMISSION_OPTIONS: Mapping[str, Mapping[str, str | tuple[str, ...]]] = {
    "claude": {
        "--add-dir": ADDS,
        "--agents": ADDS,
        "--allowedTools": ADDS,
        "--chrome": ADDS,
        "--dangerously-load-development-channels": ADDS,
        "--dangerously-skip-permissions": ADDS,
        "--ide": ADDS,
        "--mcp-config": ADDS,
        "--plugin-dir": ADDS,
        "--disable-slash-commands": LIMITS,
        "--disallowedTools": LIMITS,
        "--no-chrome": LIMITS,
        "--strict-mcp-config": LIMITS,
        "--permission-mode": DIFFERS,
        "--setting-sources": DIFFERS,
        "--settings": DIFFERS,
    },
    "codex": {
        "--sandbox": ("read-only", "workspace-write", "danger-full-access"),
        "--ask-for-approval": ("untrusted", "on-request", "never"),
        "--approve-for-me": DIFFERS,
        "--dangerously-bypass-approvals-and-sandbox": ADDS,
    },
    "pi": {"--approve": ADDS},
}
NO_PERMISSION_OPTIONS: Mapping[str, frozenset[str]] = {
    "claude": frozenset({
        "--append-system-prompt", "--debug", "--effort", "--fallback-model", "--help", "--include-partial-messages",
        "--input-format", "--max-budget-usd", "--max-turns", "--model", "--output-format", "--replay-user-messages",
        "--verbose", "--version",
    }),
    "codex": frozenset({"--config", "--model"}),
    "pi": frozenset({"--model", "--offline", "--provider", "--skill"}),
}
OPTION_ALIASES: Mapping[str, Mapping[str, str]] = {
    "claude": {"--allowed-tools": "--allowedTools", "--disallowed-tools": "--disallowedTools"},
    "codex": {"-a": "--ask-for-approval", "-c": "--config", "-m": "--model", "-s": "--sandbox"},
    "pi": {},
}
_USED_WHEN_LEFT_OUT = {"--sandbox": "workspace-write", "--ask-for-approval": "never"}
_NO_SANDBOX = "danger-full-access"


@dataclass(frozen=True, slots=True)
class MemberLaunch:
    """Where a member starts, its stored start options, and whether it runs outside the Codex sandbox."""

    folder: Path
    args: tuple[str, ...] = ()
    full_access: bool = False


def _typed(harness: str, args: tuple[str, ...]) -> dict[str, list[str]]:
    """The values of every typed option; *args* passed the validator, so a bare word is a value."""

    typed: dict[str, list[str]] = {}
    index = 0
    while index < len(args):
        name, inline, value = args[index].partition("=")
        if args[index].startswith("-c") and args[index] != "-c":
            name, inline, value = "-c", "=", args[index][2:]
        index += 1
        if not inline and index < len(args) and not args[index].startswith("-"):
            value = args[index]
            index += 1
        typed.setdefault(OPTION_ALIASES[harness].get(name, name), []).append(value)
    return typed


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def launch_permissions(harness: str, launch: MemberLaunch) -> dict[str, object]:
    """What the row keeps of *launch*; ValueError when it cannot be told."""

    table = PERMISSION_OPTIONS.get(harness)
    if table is None:
        raise ValueError(f"{harness} members cannot run without asking")
    try:
        folder = Path(launch.folder).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ValueError("the folder of this member cannot be read") from error
    typed = _typed(harness, validate_harness_launch_args(harness, launch.args))
    unknown = sorted(set(typed) - set(table) - NO_PERMISSION_OPTIONS[harness])
    if unknown:
        raise ValueError(f"mobe does not know whether {unknown[0]} carries permission")
    options: dict[str, list[str]] = {}
    for name, rule in table.items():
        values = typed.get(name, [])
        if isinstance(rule, tuple):
            free = name == "--sandbox" and launch.full_access
            options[name] = values[-1:] or [_NO_SANDBOX if free else _USED_WHEN_LEFT_OUT[name]]
        elif values:
            if name == "--add-dir":
                values = [str((folder / value).resolve()) for value in values]
            digests = [_digest(value) for value in values]
            options[name] = digests if rule == DIFFERS else sorted(set(digests))
    return {"folder": str(folder), "options": options}


def wider_permission(harness: str, agreed: object, now: Mapping[str, object]) -> str | None:
    """The first option of *now* that is wider than *agreed*; the folder is compared by the caller."""

    if not isinstance(agreed, dict) or not all(
        isinstance(values, list) and all(isinstance(value, str) for value in values) for values in agreed.values()
    ):
        raise ValueError("unreadable agreed permissions")
    for name, rule in PERMISSION_OPTIONS[harness].items():
        before, after = agreed.get(name, []), now.get(name, [])
        if isinstance(rule, tuple):
            if len(before) != 1:
                raise ValueError("unreadable agreed permissions")
            wider = rule.index(after[0]) > rule.index(before[0])
        elif rule == ADDS:
            wider = bool(set(after) - set(before))
        elif rule == LIMITS:
            wider = bool(set(before) - set(after))
        else:
            wider = before != after
        if wider:
            return name
    return None


__all__ = [
    "ADDS", "DIFFERS", "LIMITS", "MemberLaunch", "NO_PERMISSION_OPTIONS", "OPTION_ALIASES", "PERMISSION_OPTIONS",
    "launch_permissions", "wider_permission",
]
