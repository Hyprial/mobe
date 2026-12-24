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
  ``workspace-write``, or no sandbox for ``full_access``; ``--approve-for-me``
  brings ``workspace-write`` along, also under ``full_access``.  Together with a
  typed sandbox it cannot be agreed to: Codex (0.178.0) refuses to start with
  both, and a resumed session uses ``workspace-write`` whatever was typed.
- ``--approve`` for Pi counts as added even at a Git root, where a member that does
  not ask is trusted anyway, so the user is asked once although nothing changes.
- ``--approve-for-me`` is the widest Codex approval mode: its reviewer can let a
  command out of the sandbox, which ``never`` cannot.
- The approval mode comes from the function the launch uses, which also refuses a
  typed ``never`` or bypass, so nobody can agree to those.  The sandbox rule is
  code of the Codex adapter, which this module may not import; a test compares both
  for every combination (``test_codex_permissions.py``).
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

from mobe.core.domain.cells.kinds.agent.runtime.capabilities import MODEL_OPTIONS
from mobe.kernel import interactive_codex_runtime_args, validate_harness_launch_args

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
        "--ask-for-approval": ("untrusted", "on-request", "never", "approve-for-me"),
        "--dangerously-bypass-approvals-and-sandbox": ADDS,
    },
    "pi": {"--approve": ADDS, "--skill": ADDS},
}
NO_PERMISSION_OPTIONS: Mapping[str, frozenset[str]] = {
    "claude": frozenset({
        "--append-system-prompt", "--debug", "--effort", "--fallback-model", "--help", "--include-partial-messages",
        "--input-format", "--max-budget-usd", "--max-turns", "--model", "--output-format", "--replay-user-messages",
        "--verbose", "--version",
    }),
    "codex": frozenset({"--config", "--model"}),
    "pi": MODEL_OPTIONS | {"--offline"},
}
OPTION_ALIASES: Mapping[str, Mapping[str, str]] = {
    "claude": {"--allowed-tools": "--allowedTools", "--disallowed-tools": "--disallowedTools"},
    "codex": {"--approve-for-me": "--ask-for-approval", "-a": "--ask-for-approval", "-c": "--config",
              "-m": "--model", "-s": "--sandbox"},
    "pi": {},
}
_APPROVE_FOR_ME = "approve-for-me"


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
        if name == f"--{_APPROVE_FOR_ME}":
            value = _APPROVE_FOR_ME
        typed.setdefault(OPTION_ALIASES[harness].get(name, name), []).append(value)
    return typed


def _codex_in_force(args: tuple[str, ...], full_access: bool) -> dict[str, str]:
    """The approval mode and the sandbox a Codex member that does not ask really runs with."""

    typed = _typed("codex", interactive_codex_runtime_args(args, permissions="no-ask-any"))
    approval = typed["--ask-for-approval"][-1]
    if approval == _APPROVE_FOR_ME and "--sandbox" in typed:
        raise ValueError("--approve-for-me brings its own sandbox, so it cannot be used with --sandbox")
    left_out = "danger-full-access" if full_access and approval != _APPROVE_FOR_ME else "workspace-write"
    return {"--ask-for-approval": approval, "--sandbox": typed.get("--sandbox", [left_out])[-1]}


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
    args = validate_harness_launch_args(harness, launch.args)
    typed = _typed(harness, args)
    unknown = sorted(set(typed) - set(table) - NO_PERMISSION_OPTIONS[harness])
    if unknown:
        raise ValueError(f"mobe does not know whether {unknown[0]} carries permission")
    in_force = _codex_in_force(args, launch.full_access) if harness == "codex" else {}
    options: dict[str, list[str]] = {}
    for name, rule in table.items():
        values = typed.get(name, [])
        if isinstance(rule, tuple):
            options[name] = [in_force[name]]
        elif values:
            if name in ("--add-dir", "--skill"):
                try:
                    values = [str((folder / value).resolve()) for value in values]
                except (OSError, RuntimeError) as error:
                    raise ValueError(f"a folder given with {name} cannot be read") from error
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
