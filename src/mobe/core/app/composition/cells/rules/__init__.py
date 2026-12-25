"""Rules in a cell document that the member's program does not support (#2982).

- Which programs support rules is ``supports_policy`` alone.
- A save is refused only for rules it adds.  Rules already there, and fewer
  of them, always pass, so other settings of such an Agent stay editable.  A
  save may also name another program: the rules stay in the document unused
  and apply again on Claude.
- The save is judged by the program the document names, else by the one that
  runs or would start next.  With none known it passes.
- The notice names the program whose process runs.  The launch row can still
  name the previous one, because a restart into another program does not
  rewrite it; the row and the document count only while nothing runs.  The
  notice covers only rules the user
  wrote.  The daemon seeds rules into every Claude member, so without that
  difference every Agent moved away from Claude would carry the notice.
- A save can restart a member only because its saved rules are not in force
  (an earlier change of them failed, or a waiver ended).  The answer says so,
  or the save itself looks like the cause.  It compares what reconcile last
  verified, read before the write, with what the document asks for.  When
  that is unknown, busy, or more than the rules differ, it says nothing.
- That sentence never costs the save: it is worked out after the write, an
  error in it is logged and leaves it out, and the launch facts are read from
  the database only when the rules in force differ from the document's.
"""

from __future__ import annotations

from typing import Any

from mobe.core.app.composition.cells.agents import SEED_HARNESS, has_own_rules, waived_deny_rules
from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts
from mobe.core.domain.cells.interface import (
    members_with_rules,
    parse_structure,
    resolve_member_desired_spec,
    resolve_member_policy,
    supports_policy,
)
from mobe.core.domain.cells.model import Cell
from mobe.identity import AgentError
from mobe.kernel import DaemonRequestError, ipc_errors


def _saved_program(app: Any, agent: Any, member: str) -> str | None:
    facts = AppLocalMemberFacts(app).facts_for(agent.agent_id, member)
    return None if facts is None else facts.harness


def _running_program(app: Any, agent: Any, member: str) -> str | None:
    actor = getattr(getattr(app, "_harnesses", None), "actor", None)
    read = getattr(actor, "read_harnesses", None)
    launched = agent.actor if member == str(agent.uri) else member
    return next((
        row.runtime for row in (read() if callable(read) else ())
        if row.running and row.name in {agent.actor, agent.agent_id}
        and row.harness_id == f"{row.runtime}:{launched}"
    ), None)


def _next_program(agent: Any, member: str) -> str | None:
    if member != str(agent.uri):
        return None
    return getattr(agent, "preferred_harness", None) or getattr(agent, "last_harness", None)


def _adds(before: tuple[str, ...] | None, after: tuple[str, ...] | None) -> bool:
    return bool(set(after or ()) - set(before or ()))


def refuse_unsupported_rules(app: Any, agent: Any, before: Cell, after: Cell) -> None:
    """Raise when *after* adds rules to a member whose program does not support them."""

    held = members_with_rules(before)
    for name, member in members_with_rules(after).items():
        old = held.get(name)
        if old is not None and not _adds(old.allow, member.allow) and not _adds(old.deny, member.deny):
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


def reconciled_state(app: Any, cell: Cell) -> Any:
    """What reconcile last published for *cell* at its present revision, or None."""

    try:
        snapshot = app._cell_reconcile_coordinator.snapshot(cell.cell_id)
        return snapshot if snapshot.revision == cell.revision else None
    except Exception:  # noqa: BLE001 - only the restart sentence depends on it
        return None


def restarts_for_rules(
    app: Any, agent: Any, state: Any, before: Cell, after: Cell
) -> list[dict[str, str]]:
    """The members the save tries to restart only because their unchanged rules are not in force yet."""

    if state is None:
        return []
    try:
        old = {member.name: member for member in parse_structure(before).harness_members}
        live = {member.name: member for member in state.members}
        return [
            {"member": member.name, "when": "now", "reason": "rules-not-in-force"}
            for member in parse_structure(after).harness_members
            if member.name in live and old.get(member.name) == member
            and _restarts_for_rules(app, agent, live[member.name], member)
        ]
    except Exception as error:  # noqa: BLE001 - the save is done; its answer goes without the sentence
        log = getattr(app, "_log", None)
        if callable(log):
            log("warn", "cells", "cell.restart_notice_unavailable", errorType=type(error).__name__)
        return []


def _restarts_for_rules(app: Any, agent: Any, now: Any, member: Any) -> bool:
    if now.base_digest is None or not now.running or now.phase.value != "ready":
        return False
    program = member.kind or SEED_HARNESS
    if now.waiting_for_restart_turn or not supports_policy(program):
        return False
    waived = waived_deny_rules(agent)
    wanted = {
        None if rules is None else rules.digest
        for rules in (
            resolve_member_policy(
                program, member.allow, member.deny, headless=headless, waived_deny=waived
            )
            for headless in (True, False)
        )
    }
    if now.policy_digest in wanted:
        return False
    facts = AppLocalMemberFacts(app).facts_for(agent.agent_id, member.name)
    spec, _error = resolve_member_desired_spec(agent.agent_id, member, facts)
    return (
        spec is not None and not facts.held
        and now.base_digest == spec.base_digest and now.policy_digest != spec.policy_digest
    )


def rules_not_applied(app: Any, agent: Any, cell: Cell | None = None) -> list[dict[str, str]]:
    """One row per member of *agent* whose own rules its program does not support."""

    if cell is None:
        runtime = getattr(app, "_cell_runtime", None)
        try:
            cell = None if runtime is None else runtime.lookup(agent.cell_id)
        except AgentError:
            return []
    rows = []
    for member in () if cell is None else members_with_rules(cell).values():
        if not has_own_rules(agent, member.allow, member.deny):
            continue
        program = (
            _running_program(app, agent, member.name) or _saved_program(app, agent, member.name)
            or member.kind or _next_program(agent, member.name)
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


__all__ = [
    "reconciled_state", "refuse_unsupported_rules", "restarts_for_rules", "rules_not_applied",
]
