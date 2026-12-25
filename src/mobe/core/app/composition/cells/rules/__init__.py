"""Rules in a cell document that the member's program does not support (#2982).

- Which programs support rules is ``supports_policy`` alone.
- A save is refused only for rules it adds.  Rules already there, and fewer
  of them, always pass, so other settings of such an Agent stay editable.  A
  save may also name another program: the rules stay in the document unused
  and apply again on Claude.
- The save is judged by the program the document names, else by the one that
  runs or would start next.  With none known it passes.
- The notice names the program that runs, and covers only rules the user
  wrote.  The daemon seeds rules into every Claude member, so without that
  difference every Agent moved away from Claude would carry the notice.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.app.composition.cells.agents import own_rule_fields
from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts
from mobe.core.domain.cells.model import Cell
from mobe.core.domain.cells.reconcile.policy import supports_policy
from mobe.core.domain.cells.structure import CELL_MEMBERS_PARAM, StructureMember, parse_structure
from mobe.identity import AgentError
from mobe.kernel import DaemonRequestError, ipc_errors


def _saved_program(app: Any, agent: Any, member: str) -> str | None:
    facts = AppLocalMemberFacts(app).facts_for(agent.agent_id, member)
    return None if facts is None else facts.harness


def _next_program(agent: Any, member: str) -> str | None:
    if member != str(agent.uri):
        return None
    return getattr(agent, "preferred_harness", None) or getattr(agent, "last_harness", None)


def _adds(before: tuple[str, ...] | None, after: tuple[str, ...] | None) -> bool:
    return bool(set(after or ()) - set(before or ()))


def refuse_unsupported_rules(app: Any, agent: Any, before: Cell, after: Cell) -> None:
    """Raise when *after* adds rules to a member whose program does not support them."""

    held = {member.name: member for member in parse_structure(before).harness_members}
    for member in parse_structure(after).harness_members:
        old = held.get(member.name, StructureMember(member.name, member.role))
        if not _adds(old.allow, member.allow) and not _adds(old.deny, member.deny):
            continue
        program = (
            member.kind or _saved_program(app, agent, member.name) or _next_program(agent, member.name)
        )
        if program is None or supports_policy(program):
            continue
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"Not saved: {program} does not support allow or deny rules (member {member.name}). "
            "Remove the rules you added for this member and save again. Nothing was changed.",
        )


def rules_not_applied(app: Any, agent: Any) -> list[dict[str, str]]:
    """One row per member of *agent* whose own rules its program does not support."""

    runtime = getattr(app, "_cell_runtime", None)
    if runtime is None:
        return []
    try:
        cell = runtime.lookup(agent.cell_id)
    except AgentError:
        return []
    declared = None if cell is None else cell.param(CELL_MEMBERS_PARAM.key)
    if not isinstance(declared, Mapping) or not any(
        isinstance(item, Mapping) and (item.get("allow") or item.get("deny")) for item in declared.values()
    ):
        return []
    rows = []
    for member in parse_structure(cell).harness_members:
        if not (member.allow or member.deny) or not own_rule_fields(
            agent, {"allow": member.allow, "deny": member.deny}
        ):
            continue
        program = (
            _saved_program(app, agent, member.name) or member.kind or _next_program(agent, member.name)
        )
        if program is None or supports_policy(program):
            continue
        rows.append({
            "member": member.name,
            "harness": program,
            "message": (
                f"The allow and deny rules of member {member.name} do not apply: {program} does not "
                "support them. They apply again when it runs claude. To remove them, delete \"allow\" "
                "and \"deny\" for this member and save with mobe agent cell apply."
            ),
        })
    return rows


__all__ = ["refuse_unsupported_rules", "rules_not_applied"]
