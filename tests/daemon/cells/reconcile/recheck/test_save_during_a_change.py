"""An unrelated save meets a change that is still under way (#2982).

A save that leaves a member's own settings alone keeps its program, and it
must not drop what an earlier save asked for: a restart that waits for the
turn still happens and a start in flight finishes once.  Nor may it settle for
rules that are not in force: each sequence that left a member with other rules
than its document ends, one save later, with the document's rules verified.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from mobe.core.app.application.model_binding.admission import refuse
from mobe.core.domain.cells.ports import MemberTurnSet
from mobe.core.domain.cells.reconcile import (
    CellReconcileCoordinator,
    CellReconcileState,
    DictLocalMemberFacts,
    MemberEffectAction,
    MemberEffectCompletion,
    ReconcileMemberPhase,
)
from mobe.core.domain.cells.reconcile.policy import resolve_member_policy
from mobe.error import codes
from mobe.kernel import DaemonRequestError
from tests.daemon.cells.reconcile.test_recovery import (
    _agent_cell,
    _agent_id,
    _complete,
    _facts,
    _RecordingEffects,
)

LISTED_ERRORS = (
    "model-binding-cell-intent-mismatch",
    "MODEL_CONFIGURATION_CONFLICT: bind/cell-intent-mismatch",
    "MODEL_CONFIGURATION_INCOMPLETE: bind/operation-in-progress",
    "MODEL_CONFIGURATION_INCOMPLETE: bind/state-unreadable",
    "MODEL_COMBINATION_UNSUPPORTED: admission/runtime-option",
    "MODEL_RESUME_MISMATCH: admission/model-mismatch",
)


class _TurnFacts(DictLocalMemberFacts):
    """Local facts whose terminal turn stays open until the test ends it."""

    open = False

    def turns_for(self, spec: Any) -> MemberTurnSet:
        del spec
        return MemberTurnSet(complete=not self.open)


def _rig() -> tuple[CellReconcileCoordinator, _RecordingEffects, _TurnFacts, str]:
    agent_id = _agent_id()
    facts = _TurnFacts({(agent_id, "w1"): _facts(agent_id, "w1")})
    effects = _RecordingEffects()
    return CellReconcileCoordinator(facts_port=facts, effects_port=effects), effects, facts, agent_id


def _document(agent_id: str, revision: int, *, name: str = "worker", **member: object) -> Any:
    cell = _agent_cell(agent_id, cell_members={"w1": {"kind": "claude", **member}}, revision=revision)
    return replace(cell, name=name)


@pytest.mark.parametrize("waits_for", ["work", "terminal-turn"])
def test_a_rename_while_a_model_change_waits_for_the_turn_keeps_the_change(waits_for: str) -> None:
    coordinator, effects, facts, agent_id = _rig()
    first = _document(agent_id, 1, model="haiku")
    coordinator.reconcile_cell(first)
    _complete(coordinator, effects.intents[-1])
    if waits_for == "work":
        assert coordinator.begin_work(first.cell_id, "w1", "turn-1") is True
    else:
        facts.open = True
    effects.intents.clear()

    coordinator.reconcile_cell(_document(agent_id, 2, model="opus"))
    coordinator.reconcile_cell(_document(agent_id, 3, name="another name", model="opus"))
    assert effects.intents == []
    snapshot = coordinator.snapshot(first.cell_id)
    assert snapshot is not None and snapshot.revision == 3
    assert snapshot.members[0].running and snapshot.members[0].phase is ReconcileMemberPhase.STOPPING

    if waits_for == "work":
        assert coordinator.finish_work(first.cell_id, "w1", "turn-1") is True
    else:
        facts.open = False
        coordinator._recheck_turns(first.cell_id)
    [stop] = effects.intents
    assert stop.action is MemberEffectAction.STOP and stop.spec is not None and stop.spec.model == "opus"
    _complete(coordinator, stop)
    ensure = effects.intents[-1]
    assert ensure.action is MemberEffectAction.ENSURE and ensure.spec.model == "opus"
    _complete(coordinator, ensure)
    snapshot = coordinator.snapshot(first.cell_id)
    assert snapshot is not None and snapshot.members[0].phase is ReconcileMemberPhase.READY
    assert len(effects.intents) == 2


def test_a_rename_during_a_start_lets_it_finish_and_starts_no_second_one() -> None:
    coordinator, effects, _facts_port, agent_id = _rig()
    first = _document(agent_id, 1)
    coordinator.reconcile_cell(first)
    [ensure] = effects.intents
    assert ensure.fence.revision == 1
    coordinator.reconcile_cell(_document(agent_id, 2, name="another name"))
    assert effects.intents == [ensure]
    _complete(coordinator, ensure)
    snapshot = coordinator.snapshot(first.cell_id)
    assert snapshot is not None and snapshot.effective_revision == 2
    assert snapshot.members[0].phase is ReconcileMemberPhase.READY and snapshot.members[0].running
    assert effects.intents == [ensure] and coordinator.can_admit_work(first.cell_id, "w1")


def test_rules_put_back_during_work_leave_the_member_open_for_the_next_work() -> None:
    coordinator, effects, _facts_port, agent_id = _rig()
    first = _document(agent_id, 1, allow=["Read"])
    coordinator.reconcile_cell(first)
    _complete(coordinator, effects.intents[-1])
    assert coordinator.begin_work(first.cell_id, "w1", "turn-1") is True
    effects.intents.clear()

    coordinator.reconcile_cell(_document(agent_id, 2, allow=["Read", "Grep"]))
    coordinator.reconcile_cell(_document(agent_id, 3, allow=["Read"]))
    assert coordinator.finish_work(first.cell_id, "w1", "turn-1") is True
    assert effects.intents == []
    assert coordinator.begin_work(first.cell_id, "w1", "turn-2") is True


def _wanted(**rules: list[str]) -> str:
    policy = resolve_member_policy("claude", tuple(rules.get("allow", ())), tuple(rules.get("deny", ())))
    assert policy is not None
    return policy.digest


def _settle(coordinator: CellReconcileCoordinator, effects: _RecordingEffects) -> None:
    """Report success for every effect until none is left."""

    done = 0
    while done < len(effects.intents):
        _complete(coordinator, effects.intents[done])
        done += 1
    effects.intents.clear()


def _in_force(coordinator: CellReconcileCoordinator, cell: Any) -> str | None:
    snapshot = coordinator.snapshot(cell.cell_id)
    assert snapshot is not None and snapshot.state is CellReconcileState.ACTIVE
    [member] = snapshot.members
    assert member.running and member.admitting_work and member.phase is ReconcileMemberPhase.READY
    return member.policy_digest


def _fail_and_keep_previous(coordinator: CellReconcileCoordinator, intent: Any) -> None:
    coordinator.complete_effect(
        MemberEffectCompletion(
            fence=intent.fence, attempt_id=intent.attempt_id, action=intent.action, succeeded=False,
            reported_digest=intent.previous.config_digest, error_detail="not acknowledged",
        )
    )


@pytest.mark.parametrize("differs", [
    {"args": ("--verbose",)},
    {"binding_error": "MODEL_CONFIGURATION_CONFLICT: bind/cell-intent-mismatch"},
], ids=["start-arguments", "connection-error"])
def test_a_rename_during_work_neither_stops_nor_restarts_after_it(differs: dict[str, Any]) -> None:
    coordinator, effects, facts, agent_id = _rig()
    first = _document(agent_id, 1, deny=["Edit"])
    coordinator.reconcile_cell(first)
    _settle(coordinator, effects)
    assert coordinator.begin_work(first.cell_id, "w1", "turn-1")
    key = (agent_id, "w1")
    facts._facts[key] = replace(facts._facts[key], **differs)
    coordinator.reconcile_cell(_document(agent_id, 2, name="another name", deny=["Edit"]))
    snapshot = coordinator.snapshot(first.cell_id)
    assert snapshot is not None and snapshot.members[0].phase is ReconcileMemberPhase.IN_TURN
    assert snapshot.members[0].in_flight_work_id == "turn-1"
    assert coordinator.finish_work(first.cell_id, "w1", "turn-1")
    assert effects.intents == []
    assert _in_force(coordinator, first) == _wanted(deny=["Edit"])


def test_rolled_back_rules_are_applied_by_the_next_save() -> None:
    coordinator, effects, _facts_port, agent_id = _rig()
    first = _document(agent_id, 1, allow=["Read"])
    coordinator.reconcile_cell(first)
    _settle(coordinator, effects)
    coordinator.reconcile_cell(_document(agent_id, 2, allow=["Edit"]))
    [failed] = effects.intents
    _fail_and_keep_previous(coordinator, failed)
    effects.intents.clear()
    coordinator.reconcile_cell(_document(agent_id, 3, name="another name", allow=["Edit"]))
    assert [item.action for item in effects.intents] == [MemberEffectAction.POLICY_APPLY]
    _settle(coordinator, effects)
    assert _in_force(coordinator, first) == _wanted(allow=["Edit"])


def test_a_rule_removed_and_put_back_before_the_removal_ran_is_in_force_after_the_next_save() -> None:
    coordinator, effects, _facts_port, agent_id = _rig()
    first = _document(agent_id, 1, deny=["Edit"])
    coordinator.reconcile_cell(first)
    _settle(coordinator, effects)
    coordinator.reconcile_cell(_document(agent_id, 2))
    [removal] = effects.intents
    assert removal.action is MemberEffectAction.POLICY_APPLY
    coordinator.reconcile_cell(_document(agent_id, 3, deny=["Edit"]))
    _settle(coordinator, effects)
    coordinator.reconcile_cell(_document(agent_id, 4, name="another name", deny=["Edit"]))
    _settle(coordinator, effects)
    assert _in_force(coordinator, first) == _wanted(deny=["Edit"])


def test_a_model_change_that_puts_a_rule_back_during_work_is_in_force_after_the_next_save() -> None:
    coordinator, effects, _facts_port, agent_id = _rig()
    first = _document(agent_id, 1, model="haiku", deny=["Edit"])
    coordinator.reconcile_cell(first)
    _settle(coordinator, effects)
    assert coordinator.begin_work(first.cell_id, "w1", "turn-1")
    coordinator.reconcile_cell(_document(agent_id, 2, model="haiku"))
    coordinator.reconcile_cell(_document(agent_id, 3, model="opus", deny=["Edit"]))
    assert effects.intents == []
    coordinator.finish_work(first.cell_id, "w1", "turn-1")
    _settle(coordinator, effects)
    coordinator.reconcile_cell(_document(agent_id, 4, name="another name", model="opus", deny=["Edit"]))
    launched = [item.spec.model for item in effects.intents if item.spec is not None]
    _settle(coordinator, effects)
    assert launched and set(launched) == {"opus"}
    assert _in_force(coordinator, first) == _wanted(deny=["Edit"])


def test_rules_no_longer_waived_are_in_force_after_an_unrelated_save() -> None:
    coordinator, effects, facts, agent_id = _rig()
    key = (agent_id, "w1")
    facts._facts[key] = replace(facts._facts[key], waived_deny=("Edit",))
    rules = {"deny": ["Edit", "Write"]}
    first = _document(agent_id, 1, **rules)
    coordinator.reconcile_cell(first)
    _settle(coordinator, effects)
    assert _in_force(coordinator, first) == _wanted(deny=["Write"])
    facts._facts[key] = replace(facts._facts[key], waived_deny=())
    coordinator.reconcile_cell(_document(agent_id, 2, name="another name", **rules))
    _settle(coordinator, effects)
    assert _in_force(coordinator, first) == _wanted(**rules)


def test_a_rename_that_arrives_with_a_recheck_does_not_swallow_it() -> None:
    coordinator, effects, _facts_port, agent_id = _rig()
    first = _document(agent_id, 1, model="haiku", deny=["Edit"])
    coordinator.reconcile_cell(first)
    _settle(coordinator, effects)
    rules = {"model": "opus", "deny": ["Edit", "Write"]}
    coordinator.reconcile_cell(_document(agent_id, 2, **rules))
    _complete(coordinator, effects.intents[-1])
    ensure = effects.intents[-1]
    assert ensure.action is MemberEffectAction.ENSURE and ensure.previous is not None
    _fail_and_keep_previous(coordinator, ensure)
    effects.intents.clear()
    coordinator.on_index((_document(agent_id, 3, name="another name", **rules),), recheck=("w1",))
    assert effects.intents
    _settle(coordinator, effects)
    assert _in_force(coordinator, first) == _wanted(deny=["Edit", "Write"])


@pytest.mark.parametrize(("error", "held", "stops"), [
    *((error, False, False) for error in LISTED_ERRORS),
    (f"{codes.MODEL_CONFIGURATION_CONFLICT}: bind/cell-intent-mismatch", True, True),
    (f"{codes.MODEL_CONFIGURATION_INCOMPLETE}: bind/destroy-cleanup-pending", False, True),
    ("an error added later", False, True),
])
def test_only_listed_connection_errors_keep_a_member_that_is_not_held(
    error: str, held: bool, stops: bool,
) -> None:
    coordinator, effects, facts, agent_id = _rig()
    first = _document(agent_id, 1, deny=["Edit"])
    coordinator.reconcile_cell(first)
    _settle(coordinator, effects)
    key = (agent_id, "w1")
    facts._facts[key] = replace(facts._facts[key], binding_error=error, held=held)
    coordinator.reconcile_cell(_document(agent_id, 2, name="another name", deny=["Edit"]))
    assert [(item.action, item.spec) for item in effects.intents] == (
        [(MemberEffectAction.STOP, None)] if stops else []
    )
    if not stops:
        assert _in_force(coordinator, first) == _wanted(deny=["Edit"])


@pytest.mark.parametrize(("code", "phase", "reason"), [
    (codes.MODEL_CONFIGURATION_CONFLICT, "bind", "cell-intent-mismatch"),
    (codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "operation-in-progress"),
    (codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "state-unreadable"),
    (codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option"),
    (codes.MODEL_RESUME_MISMATCH, "admission", "model-mismatch"),
])
def test_the_listed_errors_are_written_as_the_connection_check_reports_them(
    code: str, phase: str, reason: str,
) -> None:
    from mobe.core.domain.cells.reconcile.planner import KEPT_BINDING_ERRORS

    with pytest.raises(DaemonRequestError) as error:
        refuse(code, phase, reason)
    assert str(error.value) in LISTED_ERRORS and KEPT_BINDING_ERRORS == set(LISTED_ERRORS)
