"""An operator recheck that arrives while an effect is in flight runs once that effect settles (KP-286)."""

from __future__ import annotations

import uuid

from mobe.core.domain.cells.model import Cell, CellBinding, CellMember, CellScope
from mobe.core.domain.cells.reconcile import (
    CellReconcileCoordinator,
    CellReconcileState,
    DesiredMemberSpec,
    DictLocalMemberFacts,
    LocalMemberLaunchFacts,
    MemberEffectAction,
    MemberEffectCompletion,
    MemberEffectIntent,
    MemberTurnSet,
)
from mobe.kernel import subject_cell_id
from tests.daemon.cells.runtime.cell_runtime_support import authority_for

OWNER_AUTHORITY = authority_for("user:owner1")


class _RecordingEffects:
    def __init__(self) -> None:
        self.intents: list[MemberEffectIntent] = []

    def submit(self, intent: MemberEffectIntent) -> None:
        self.intents.append(intent)


class _CarrierFacts(DictLocalMemberFacts):
    turn_open = True

    def turns_for(self, spec: DesiredMemberSpec) -> MemberTurnSet | None:
        return MemberTurnSet(complete=not self.turn_open)


def _rig(
    facts_type: type[DictLocalMemberFacts] = DictLocalMemberFacts,
) -> tuple[CellReconcileCoordinator, _RecordingEffects, Cell, DictLocalMemberFacts]:
    aid = f"a.{uuid.uuid4().hex[:24]}a"
    facts = facts_type({
        (aid, "w1"): LocalMemberLaunchFacts(
            agent_id=aid, member="w1", harness="claude", cwd="/tmp/work",
            command=("/usr/bin/claude",),
        )
    })
    effects = _RecordingEffects()
    coordinator = CellReconcileCoordinator(facts_port=facts, effects_port=effects)
    cell = Cell(
        cell_id=subject_cell_id("agent", aid),
        kind="agent",
        authority=OWNER_AUTHORITY,
        scope=CellScope.of_org(),
        binding=CellBinding.subject(aid),
        name="worker",
        members=(CellMember("w1", "harness"),),
        params={"cell.members": {"w1": {}}},
        revision=1,
    )
    coordinator.reconcile_cell(cell)
    return coordinator, effects, cell, facts


def _settle(
    coordinator: CellReconcileCoordinator,
    intent: MemberEffectIntent,
    *,
    succeeded: bool = True,
    reported: str | None = None,
    adopted: bool = False,
) -> None:
    if reported is None and intent.spec is not None and intent.action is not MemberEffectAction.STOP:
        reported = intent.spec.config_digest
    coordinator.complete_effect(
        MemberEffectCompletion(
            fence=intent.fence,
            attempt_id=intent.attempt_id,
            action=intent.action,
            succeeded=succeeded,
            reported_digest=reported,
            adopted=adopted,
            error_code=None if succeeded else "MEMBER_NOT_READY",
            error_detail=None if succeeded else "w1 did not report ready",
        )
    )


def _kept(coordinator: CellReconcileCoordinator, intent: MemberEffectIntent) -> None:
    _settle(coordinator, intent, succeeded=False)


def _state(coordinator: CellReconcileCoordinator, cell: Cell) -> CellReconcileState:
    snapshot = coordinator.snapshot(cell.cell_id)
    assert snapshot is not None
    return snapshot.state


def test_a_recheck_during_an_in_flight_ensure_runs_once_when_it_completes() -> None:
    coordinator, effects, cell, _ = _rig()
    _kept(coordinator, effects.intents[-1])
    coordinator.reconcile_cell(cell, recheck=("w1",))
    in_flight = effects.intents[-1]
    issued = len(effects.intents)

    coordinator.reconcile_cell(cell, recheck=("w1",))
    coordinator.reconcile_cell(cell, recheck=("w1",))
    assert len(effects.intents) == issued

    _kept(coordinator, in_flight)
    assert len(effects.intents) == issued + 1
    deferred = effects.intents[-1]
    assert deferred.fence.member == "w1" and deferred.action is MemberEffectAction.ENSURE

    _settle(coordinator, deferred)
    assert _state(coordinator, cell) is not CellReconcileState.DEGRADED
    assert len(effects.intents) == issued + 1


def test_rechecks_merged_while_in_flight_run_once_and_never_again() -> None:
    coordinator, effects, cell, _ = _rig()
    _kept(coordinator, effects.intents[-1])
    coordinator.reconcile_cell(cell, recheck=("w1",))
    coordinator.reconcile_cell(cell, recheck=("w1",))
    coordinator.reconcile_cell(cell, recheck=("w1",))
    in_flight = effects.intents[-1]
    issued = len(effects.intents)

    _kept(coordinator, in_flight)
    assert len(effects.intents) == issued + 1
    deferred = effects.intents[-1]
    assert deferred is not in_flight and deferred.action is MemberEffectAction.ENSURE

    _kept(coordinator, deferred)
    assert len(effects.intents) == issued + 1
    assert _state(coordinator, cell) is CellReconcileState.DEGRADED


def test_a_completion_without_a_recheck_issues_nothing() -> None:
    coordinator, effects, cell, _ = _rig()
    _kept(coordinator, effects.intents[-1])
    coordinator.reconcile_cell(cell, recheck=("w1",))
    issued = len(effects.intents)

    _kept(coordinator, effects.intents[-1])
    assert len(effects.intents) == issued
    assert _state(coordinator, cell) is CellReconcileState.DEGRADED


def test_a_recheck_during_a_drift_restart_waits_for_the_restart_to_finish() -> None:
    coordinator, effects, cell, facts = _rig(_CarrierFacts)
    assert isinstance(facts, _CarrierFacts)
    facts.turn_open = False
    _kept(coordinator, effects.intents[-1])
    coordinator.reconcile_cell(cell, recheck=("w1",))
    _settle(coordinator, effects.intents[-1], reported="0" * 64, adopted=True)
    stop = effects.intents[-1]
    assert stop.action is MemberEffectAction.STOP

    coordinator.reconcile_cell(cell, recheck=("w1",))
    issued = len(effects.intents)
    _settle(coordinator, stop)
    assert len(effects.intents) == issued + 1
    relaunch = effects.intents[-1]
    assert relaunch.action is MemberEffectAction.ENSURE

    _kept(coordinator, relaunch)
    assert len(effects.intents) == issued + 2
    deferred = effects.intents[-1]
    assert deferred.action is MemberEffectAction.ENSURE and deferred is not relaunch
    _settle(coordinator, deferred)
    assert _state(coordinator, cell) is not CellReconcileState.DEGRADED


def test_a_recheck_kept_while_a_drift_restart_waits_for_its_carrier_runs_after_the_restart() -> None:
    coordinator, effects, cell, facts = _rig(_CarrierFacts)
    assert isinstance(facts, _CarrierFacts)
    _kept(coordinator, effects.intents[-1])
    coordinator.reconcile_cell(cell, recheck=("w1",))
    in_flight = effects.intents[-1]
    coordinator.reconcile_cell(cell, recheck=("w1",))
    issued = len(effects.intents)

    _settle(coordinator, in_flight, reported="0" * 64, adopted=True)
    assert len(effects.intents) == issued

    facts.turn_open = False
    coordinator._recheck_turns(cell.cell_id)
    assert len(effects.intents) == issued + 1
    stop = effects.intents[-1]
    assert stop.action is MemberEffectAction.STOP
    _settle(coordinator, stop)
    relaunch = effects.intents[-1]
    assert relaunch.action is MemberEffectAction.ENSURE

    _kept(coordinator, relaunch)
    assert len(effects.intents) == issued + 3
    deferred = effects.intents[-1]
    assert deferred.action is MemberEffectAction.ENSURE and deferred is not relaunch
    _settle(coordinator, deferred)
    assert _state(coordinator, cell) is not CellReconcileState.DEGRADED
