"""An unrelated save meets a change that is still under way (#2982).

A save that leaves a member's own settings alone keeps its program, and it
must not drop what an earlier save asked for: a restart that waits for the
turn still happens, a start in flight finishes once, and rules that were
rolled back stay rolled back until the rules are saved differently.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from mobe.core.domain.cells.ports import MemberTurnSet
from mobe.core.domain.cells.reconcile import (
    CellReconcileCoordinator,
    CellReconcileState,
    DictLocalMemberFacts,
    MemberEffectAction,
    MemberEffectCompletion,
    ReconcileMemberPhase,
)
from tests.daemon.cells.reconcile.test_recovery import (
    _agent_cell,
    _agent_id,
    _complete,
    _facts,
    _RecordingEffects,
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
    coordinator.reconcile_cell(_document(agent_id, 2, name="another name"))
    assert effects.intents == [ensure]
    _complete(coordinator, ensure)
    snapshot = coordinator.snapshot(first.cell_id)
    assert snapshot is not None and snapshot.effective_revision == 2
    assert snapshot.members[0].phase is ReconcileMemberPhase.READY and snapshot.members[0].running
    assert effects.intents == [ensure] and coordinator.can_admit_work(first.cell_id, "w1")


def test_rolled_back_rules_are_tried_again_only_after_the_rules_are_saved_differently() -> None:
    coordinator, effects, _facts_port, agent_id = _rig()
    first = _document(agent_id, 1, allow=["Read"])
    coordinator.reconcile_cell(first)
    _complete(coordinator, effects.intents[-1])
    coordinator.reconcile_cell(_document(agent_id, 2, allow=["Edit"]))
    failed = effects.intents[-1]
    assert failed.action is MemberEffectAction.POLICY_APPLY and failed.previous is not None
    coordinator.complete_effect(
        MemberEffectCompletion(
            fence=failed.fence, attempt_id=failed.attempt_id, action=failed.action, succeeded=False,
            reported_digest=failed.previous.config_digest, error_detail="not acknowledged",
        )
    )
    effects.intents.clear()

    for revision, name in ((3, "another name"), (4, "another name")):
        coordinator.reconcile_cell(_document(agent_id, revision, name=name, allow=["Edit"]))
    assert effects.intents == []
    snapshot = coordinator.snapshot(first.cell_id)
    assert snapshot is not None and snapshot.state is CellReconcileState.DEGRADED
    assert snapshot.members[0].running and snapshot.members[0].last_error == "not acknowledged"

    coordinator.reconcile_cell(_document(agent_id, 5, allow=["Read"]))
    assert effects.intents == []
    snapshot = coordinator.snapshot(first.cell_id)
    assert snapshot is not None and snapshot.members[0].last_error is None
    coordinator.reconcile_cell(_document(agent_id, 6, allow=["Edit"]))
    [again] = effects.intents
    assert again.action is MemberEffectAction.POLICY_APPLY
    _complete(coordinator, again)
    snapshot = coordinator.snapshot(first.cell_id)
    assert snapshot is not None and snapshot.members[0].policy_digest == again.spec.policy_digest
