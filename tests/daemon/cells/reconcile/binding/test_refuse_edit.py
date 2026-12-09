"""Refused cell edits against a committed model binding (coordinator ruling 1, 2026-12-09).

A document member whose kind or model disagrees with the live member's
binding is refused: no stop, no ensure, the member stops admitting work, the
cell is DEGRADED with the binding refusal, and reverting the edit recovers.
A member that is not live keeps ``fail-missing-facts``, and any other missing
local fact still stops a live member.

Coordinator ruling A (2026-12-09): a binding operation still in progress
(``MODEL_CONFIGURATION_INCOMPLETE`` + ``operation-in-progress``) is refused
the same way, and a re-read of the same revision after the binding settles
acts on the held member: a finalised new model restarts it, a cancelled
operation returns it to the old binding, and a member that was not live
starts only then.
"""

from __future__ import annotations

from mobe.core.domain.cells.reconcile import (
    REASON_BINDING_IN_PROGRESS,
    REASON_BINDING_INTENT_MISMATCH,
    CellReconcileCoordinator,
    CellReconcileState,
    DictLocalMemberFacts,
    LocalMemberLaunchFacts,
    MemberEffectAction,
    MemberEffectCompletion,
    ReconcileMemberPhase,
)
from tests.daemon.cells.reconcile.test_empty_degraded import (
    _agent_cell,
    _agent_id,
    _RecordingEffects,
)

_MODEL = "group/test"


class _Facts(DictLocalMemberFacts):
    def __init__(self, agent_id: str) -> None:
        super().__init__({})
        self.agent_id = agent_id
        self.cwd: str | None = "/tmp/work"
        self.model = _MODEL
        self.binding_error: str | None = None

    def facts_for(self, agent_id: str, member: str) -> LocalMemberLaunchFacts | None:
        if self.binding_error is not None:
            return LocalMemberLaunchFacts(agent_id, member, binding_error=self.binding_error)
        return LocalMemberLaunchFacts(
            agent_id=agent_id,
            member=member,
            harness="claude",
            cwd=self.cwd,
            command=("/usr/bin/claude",),
            model=self.model,
            model_binding={"bindingRef": "b1", "model": self.model},
        )


def _cell(agent_id: str, *, model: str, revision: int):
    return _agent_cell(
        agent_id,
        members=(("w1", "harness"),),
        cell_members={"w1": {"kind": "claude", "model": model}},
        entry="w1",
        revision=revision,
    )


def _complete(coordinator: CellReconcileCoordinator, intent) -> None:
    coordinator.complete_effect(
        MemberEffectCompletion(
            fence=intent.fence,
            attempt_id=intent.attempt_id,
            action=intent.action,
            succeeded=True,
            reported_digest=None if intent.spec is None else intent.spec.config_digest,
        )
    )


def _ready() -> tuple[str, _Facts, _RecordingEffects, CellReconcileCoordinator]:
    aid = _agent_id()
    facts = _Facts(aid)
    effects = _RecordingEffects()
    coordinator = CellReconcileCoordinator(facts_port=facts, effects_port=effects)
    coordinator.reconcile_cell(_cell(aid, model=_MODEL, revision=1))
    _complete(coordinator, effects.intents.pop())
    return aid, facts, effects, coordinator


def test_a_live_member_refuses_a_mismatched_edit_and_a_revert_recovers() -> None:
    aid, _facts, effects, coordinator = _ready()
    cell_id = _cell(aid, model=_MODEL, revision=1).cell_id
    assert coordinator.can_admit_work(cell_id, "w1")

    refused = coordinator.reconcile_cell(_cell(aid, model="group/other", revision=2))

    assert refused is not None and effects.intents == []
    assert refused.state is CellReconcileState.DEGRADED
    assert refused.reason == REASON_BINDING_INTENT_MISMATCH
    member = refused.members[0]
    assert member.running is True and member.phase is ReconcileMemberPhase.READY
    assert member.admitting_work is False
    assert member.last_error == REASON_BINDING_INTENT_MISMATCH
    assert not coordinator.can_admit_work(cell_id, "w1")

    recovered = coordinator.reconcile_cell(_cell(aid, model=_MODEL, revision=3))

    assert recovered is not None and effects.intents == []
    assert recovered.state is CellReconcileState.ACTIVE
    assert recovered.members[0].last_error is None
    assert recovered.admitting_members == frozenset({"w1"})
    assert coordinator.can_admit_work(cell_id, "w1")


def test_a_turn_finishing_under_a_refused_edit_stays_closed() -> None:
    aid, _facts, effects, coordinator = _ready()
    cell_id = _cell(aid, model=_MODEL, revision=1).cell_id
    assert coordinator.begin_work(cell_id, "w1", "turn-1")

    coordinator.reconcile_cell(_cell(aid, model="group/other", revision=2))
    assert coordinator.finish_work(cell_id, "w1", "turn-1")

    snapshot = coordinator.snapshot(cell_id)
    assert snapshot is not None and effects.intents == []
    assert snapshot.state is CellReconcileState.DEGRADED
    assert snapshot.members[0].running is True
    assert not coordinator.can_admit_work(cell_id, "w1")


def test_an_ensure_settling_under_a_refused_edit_keeps_admission_closed() -> None:
    aid = _agent_id()
    effects = _RecordingEffects()
    coordinator = CellReconcileCoordinator(facts_port=_Facts(aid), effects_port=effects)
    coordinator.reconcile_cell(_cell(aid, model=_MODEL, revision=1))
    ensure = effects.intents.pop()

    coordinator.reconcile_cell(_cell(aid, model="group/other", revision=2))
    _complete(coordinator, ensure)

    snapshot = coordinator.snapshot(ensure.fence.cell_id)
    assert snapshot is not None and effects.intents == []
    assert snapshot.state is CellReconcileState.DEGRADED
    assert snapshot.members[0].running is True
    assert snapshot.members[0].last_error == REASON_BINDING_INTENT_MISMATCH
    assert snapshot.admitting_members == frozenset()


def test_a_member_that_is_not_live_keeps_the_missing_facts_failure() -> None:
    aid = _agent_id()
    effects = _RecordingEffects()
    coordinator = CellReconcileCoordinator(facts_port=_Facts(aid), effects_port=effects)

    snapshot = coordinator.reconcile_cell(_cell(aid, model="group/other", revision=1))

    assert snapshot is not None and effects.intents == []
    assert snapshot.state is CellReconcileState.DEGRADED
    assert snapshot.members[0].phase is ReconcileMemberPhase.FAILED
    assert snapshot.members[0].last_error == REASON_BINDING_INTENT_MISMATCH


def test_a_real_missing_fact_still_stops_a_live_member() -> None:
    aid, facts, effects, coordinator = _ready()
    facts.cwd = None

    snapshot = coordinator.reconcile_cell(_cell(aid, model=_MODEL, revision=2))

    assert snapshot is not None
    assert [intent.action for intent in effects.intents] == [MemberEffectAction.STOP]
    assert snapshot.state is CellReconcileState.DEGRADED
    assert (snapshot.members[0].last_error or "").startswith("missing-local-facts")


def _hold(model: str) -> tuple[str, _Facts, _RecordingEffects, CellReconcileCoordinator]:
    aid, facts, effects, coordinator = _ready()
    facts.binding_error = REASON_BINDING_IN_PROGRESS
    held = coordinator.reconcile_cell(_cell(aid, model=model, revision=2))
    assert held is not None and effects.intents == []
    assert held.state is CellReconcileState.DEGRADED
    assert held.members[0].running is True
    assert held.members[0].last_error == REASON_BINDING_IN_PROGRESS
    assert held.admitting_members == frozenset()
    return aid, facts, effects, coordinator


def test_a_finalised_binding_restarts_the_held_member_with_its_new_model() -> None:
    aid, facts, effects, coordinator = _hold("group/other")
    facts.binding_error = None
    facts.model = "group/other"

    coordinator.on_index((_cell(aid, model="group/other", revision=2),))

    assert effects.intents, "the re-read after finalisation must restart the held member"
    assert effects.intents[0].action is MemberEffectAction.STOP
    assert effects.intents[0].spec is not None and effects.intents[0].spec.model == "group/other"


def test_a_cancelled_binding_returns_the_held_member_to_its_old_model() -> None:
    aid, facts, effects, coordinator = _hold("group/other")
    coordinator.reconcile_cell(_cell(aid, model=_MODEL, revision=3))
    assert effects.intents == []
    facts.binding_error = None

    coordinator.on_index((_cell(aid, model=_MODEL, revision=3),))

    snapshot = coordinator.snapshot(_cell(aid, model=_MODEL, revision=3).cell_id)
    assert snapshot is not None and effects.intents == []
    assert snapshot.state is CellReconcileState.ACTIVE
    assert snapshot.members[0].running is True and snapshot.members[0].last_error is None
    assert snapshot.admitting_members == frozenset({"w1"})


def test_a_member_that_is_not_live_starts_only_after_its_binding_settles() -> None:
    aid = _agent_id()
    facts = _Facts(aid)
    facts.binding_error = REASON_BINDING_IN_PROGRESS
    effects = _RecordingEffects()
    coordinator = CellReconcileCoordinator(facts_port=facts, effects_port=effects)

    waiting = coordinator.reconcile_cell(_cell(aid, model=_MODEL, revision=1))
    assert waiting is not None and effects.intents == []
    assert waiting.members[0].phase is ReconcileMemberPhase.FAILED
    facts.binding_error = None

    coordinator.on_index((_cell(aid, model=_MODEL, revision=1),))

    assert [intent.action for intent in effects.intents] == [MemberEffectAction.ENSURE]
