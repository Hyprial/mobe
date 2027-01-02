"""Epoch/revision/member completion fencing and actor restart recovery tests (I6-2)."""

from __future__ import annotations

import sqlite3
import threading
import uuid
from dataclasses import replace
from queue import SimpleQueue
from unittest.mock import Mock

import pytest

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
    ReconcileFence,
    ReconcileMemberPhase,
)
from mobe.kernel import AdmissionResult, create_actor_host, subject_cell_id
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.runtime.cell_runtime_support import authority_for

OWNER_AUTHORITY = authority_for("user:owner1")


class _NoOpenWork(DictLocalMemberFacts):
    """hc reports that the member has no open work, so a restart may stop it."""

    def turns_for(self, spec: DesiredMemberSpec) -> MemberTurnSet:
        return MemberTurnSet(complete=True)


class _RecordingEffects:
    def __init__(self) -> None:
        self.intents: list[MemberEffectIntent] = []

    def submit(self, intent: MemberEffectIntent) -> None:
        self.intents.append(intent)


def _agent_id(label: str = "a") -> str:
    return f"a.{uuid.uuid4().hex[:24]}{label}"


def _agent_cell(
    agent_id: str,
    *,
    members: tuple[tuple[str, str], ...] = (("w1", "harness"),),
    cell_members: dict[str, dict[str, object]] | None = None,
    revision: int = 1,
) -> Cell:
    return Cell(
        cell_id=subject_cell_id("agent", agent_id),
        kind="agent",
        authority=OWNER_AUTHORITY,
        scope=CellScope.of_org(),
        binding=CellBinding.subject(agent_id),
        name="worker",
        members=tuple(CellMember(ref, role) for ref, role in members),
        params={"cell.members": cell_members} if cell_members else {},
        revision=revision,
    )


def _facts(agent_id: str, member: str) -> LocalMemberLaunchFacts:
    return LocalMemberLaunchFacts(
        agent_id=agent_id,
        member=member,
        harness="claude",
        cwd="/tmp/work",
        command=("/usr/bin/claude",),
    )


def test_stale_revision_epoch_and_member_completions_never_overwrite_state() -> None:
    aid = _agent_id()
    facts = _NoOpenWork({(aid, "w1"): _facts(aid, "w1")})
    effects = _RecordingEffects()
    coordinator = CellReconcileCoordinator(facts_port=facts, effects_port=effects)

    rev1 = _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "haiku"}}, revision=1)
    coordinator.reconcile_cell(rev1)
    intent_v1 = effects.intents[0]

    rev2 = _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "opus"}}, revision=2)
    coordinator.reconcile_cell(rev2)
    stop_v2 = effects.intents[-1]
    assert stop_v2.fence.revision == 2
    assert stop_v2.action is MemberEffectAction.STOP

    assert (
        coordinator.complete_effect(
            MemberEffectCompletion(
                fence=intent_v1.fence,
                attempt_id=intent_v1.attempt_id,
                action=MemberEffectAction.ENSURE,
                succeeded=False,
                error_code="STALE_FAILURE",
            )
        )
        is None
    )
    coordinator.complete_effect(
        MemberEffectCompletion(
            fence=stop_v2.fence,
            attempt_id=stop_v2.attempt_id,
            action=MemberEffectAction.STOP,
            succeeded=True,
        )
    )
    intent_v2 = effects.intents[-1]
    assert intent_v2.action is MemberEffectAction.ENSURE
    assert intent_v2.spec is not None

    assert (
        coordinator.complete_effect(
            MemberEffectCompletion(
                fence=ReconcileFence(rev2.cell_id, "ce-wrong-epoch", 2, "w1"),
                attempt_id=intent_v2.attempt_id,
                action=MemberEffectAction.ENSURE,
                succeeded=True,
                reported_digest=intent_v2.spec.config_digest,
            )
        )
        is None
    )
    assert (
        coordinator.complete_effect(
            MemberEffectCompletion(
                fence=ReconcileFence(rev2.cell_id, intent_v2.fence.epoch, 2, "other-member"),
                attempt_id=intent_v2.attempt_id,
                action=MemberEffectAction.ENSURE,
                succeeded=True,
                reported_digest=intent_v2.spec.config_digest,
            )
        )
        is None
    )

    snap_valid = coordinator.complete_effect(
        MemberEffectCompletion(
            fence=intent_v2.fence,
            attempt_id=intent_v2.attempt_id,
            action=MemberEffectAction.ENSURE,
            succeeded=True,
            reported_digest=intent_v2.spec.config_digest,
        )
    )
    assert snap_valid is not None
    assert snap_valid.state is CellReconcileState.ACTIVE
    assert snap_valid.members[0].phase is ReconcileMemberPhase.READY
    assert snap_valid.stale_completions_ignored == 3


def test_actor_restart_changes_epoch_and_blocks_old_epoch_completion() -> None:
    aid = _agent_id()
    facts = DictLocalMemberFacts({(aid, "w1"): _facts(aid, "w1")})
    effects = _RecordingEffects()
    host = create_actor_host()
    coordinator = CellReconcileCoordinator(
        facts_port=facts, effects_port=effects, actor_host=host
    )
    try:
        rev1 = _agent_cell(aid, cell_members={"w1": {"kind": "claude"}}, revision=1)
        coordinator.reconcile_cell(rev1)
        wait_until(
            lambda: coordinator.snapshot(rev1.cell_id) is not None
            and len(effects.intents) >= 1
        )
        snap1 = coordinator.snapshot(rev1.cell_id)
        assert snap1 is not None
        first_epoch = snap1.epoch
        first_intent = effects.intents[0]

        coordinator.restart_cell_actor(rev1.cell_id)
        wait_until(
            lambda: (snap := coordinator.snapshot(rev1.cell_id)) is not None
            and snap.epoch != first_epoch
            and len(effects.intents) >= 2
        )
        snap_restarted = coordinator.snapshot(rev1.cell_id)
        assert snap_restarted is not None

        coordinator.complete_effect(
            MemberEffectCompletion(
                fence=first_intent.fence,
                attempt_id=first_intent.attempt_id,
                action=MemberEffectAction.ENSURE,
                succeeded=True,
                reported_digest=first_intent.spec.config_digest,
            )
        )
        wait_until(
            lambda: (snap := coordinator.snapshot(rev1.cell_id)) is not None
            and snap.stale_completions_ignored >= 1
        )
        latest_intent = effects.intents[-1]
        assert latest_intent.fence.epoch == snap_restarted.epoch
        assert latest_intent.spec is not None
        coordinator.complete_effect(
            MemberEffectCompletion(
                fence=latest_intent.fence,
                attempt_id=latest_intent.attempt_id,
                action=MemberEffectAction.ENSURE,
                succeeded=True,
                reported_digest=latest_intent.spec.config_digest,
            )
        )
        wait_until(
            lambda: (snap := coordinator.snapshot(rev1.cell_id)) is not None
            and snap.state is CellReconcileState.ACTIVE
        )
    finally:
        coordinator.close()
        assert host.shutdown()


def test_stale_revision_never_overwrites_restart_recovery_source_sync_and_host() -> None:
    aid = _agent_id()
    facts = DictLocalMemberFacts({(aid, "w1"): _facts(aid, "w1")})

    for use_host in (False, True):
        effects = _RecordingEffects()
        host = create_actor_host() if use_host else None
        coordinator = CellReconcileCoordinator(
            facts_port=facts, effects_port=effects, actor_host=host
        )
        try:
            rev2 = _agent_cell(
                aid,
                cell_members={"w1": {"kind": "claude", "model": "opus"}},
                revision=2,
            )
            snap2 = coordinator.reconcile_cell(rev2)
            assert snap2 is not None
            assert snap2.revision == 2
            assert snap2.effective_revision == 2

            stale_rev1 = _agent_cell(
                aid,
                cell_members={"w1": {"kind": "claude", "model": "haiku"}},
                revision=1,
            )
            snap_after_stale = coordinator.reconcile_cell(stale_rev1)
            assert snap_after_stale is not None
            assert snap_after_stale.revision == 2
            assert snap_after_stale.effective_revision == 2

            rebuilt = coordinator.restart_cell_actor(rev2.cell_id)
            assert rebuilt is not None
            assert rebuilt.revision == 2
            assert rebuilt.effective_revision == 2
            assert effects.intents[-1].spec is not None
            assert effects.intents[-1].spec.model == "opus"
        finally:
            coordinator.close()
            if host is not None:
                assert host.shutdown()


def test_actor_host_work_admission_and_reconcile_use_real_actor_replies() -> None:
    aid = _agent_id()
    facts = DictLocalMemberFacts({(aid, "w1"): _facts(aid, "w1")})
    effects = _RecordingEffects()
    host = create_actor_host()
    coordinator = CellReconcileCoordinator(
        facts_port=facts, effects_port=effects, actor_host=host
    )
    try:
        rev1 = _agent_cell(aid, cell_members={"w1": {"kind": "claude"}}, revision=1)
        snap1 = coordinator.reconcile_cell(rev1)
        assert snap1 is not None
        assert snap1.revision == 1
        assert len(effects.intents) == 1
        intent = effects.intents[0]
        assert intent.spec is not None
        coordinator.complete_effect(
            MemberEffectCompletion(
                fence=intent.fence,
                attempt_id=intent.attempt_id,
                action=MemberEffectAction.ENSURE,
                succeeded=True,
                reported_digest=intent.spec.config_digest,
            )
        )
        wait_until(lambda: coordinator.can_admit_work(rev1.cell_id, "w1"))

        assert coordinator.begin_work(rev1.cell_id, "w1", "work-1") is True
        assert coordinator.begin_work(rev1.cell_id, "w1", "work-2") is False
        assert coordinator.begin_work(rev1.cell_id, "unknown", "work-3") is False
        assert coordinator.finish_work(rev1.cell_id, "w1", "wrong-work") is False
        assert coordinator.finish_work(rev1.cell_id, "w1", "work-1") is True
        assert coordinator.begin_work(rev1.cell_id, "w1", "work-4") is True

        rev2_removed = _agent_cell(aid, members=(), revision=2)
        snap2 = coordinator.reconcile_cell(rev2_removed)
        assert snap2 is not None
        assert snap2.revision == 2
        assert coordinator.begin_work(rev1.cell_id, "w1", "work-5") is False
        assert coordinator.finish_work(rev1.cell_id, "w1", "work-4") is True

        coordinator.close()
        assert coordinator.begin_work(rev1.cell_id, "w1", "work-6") is False
        assert coordinator.finish_work(rev1.cell_id, "w1", "work-4") is False
        assert coordinator.reconcile_cell(rev2_removed) is None
    finally:
        coordinator.close()
        assert host.shutdown()


def test_same_revision_conflict_never_overwrites_restart_recovery_source_and_keeps_degraded() -> None:
    aid = _agent_id()
    facts = DictLocalMemberFacts({(aid, "w1"): _facts(aid, "w1")})

    for use_host in (False, True):
        effects = _RecordingEffects()
        host = create_actor_host() if use_host else None
        coordinator = CellReconcileCoordinator(
            facts_port=facts, effects_port=effects, actor_host=host
        )
        try:
            rev1 = _agent_cell(
                aid,
                cell_members={"w1": {"kind": "claude", "model": "sonnet"}},
                revision=1,
            )
            snap1 = coordinator.reconcile_cell(rev1)
            assert snap1 is not None
            assert len(effects.intents) == 1
            intent1 = effects.intents[0]
            assert intent1.spec is not None
            coordinator.complete_effect(
                MemberEffectCompletion(
                    fence=intent1.fence,
                    attempt_id=intent1.attempt_id,
                    action=MemberEffectAction.ENSURE,
                    succeeded=True,
                    reported_digest=intent1.spec.config_digest,
                )
            )
            wait_until(lambda: coordinator.can_admit_work(rev1.cell_id, "w1"))

            conflict_rev1 = _agent_cell(
                aid,
                cell_members={"w1": {"kind": "claude", "model": "opus"}},
                revision=1,
            )
            snap_conflict = coordinator.reconcile_cell(conflict_rev1)
            assert snap_conflict is not None
            assert snap_conflict.state is CellReconcileState.DEGRADED
            assert snap_conflict.reason == "revision-conflict"
            assert coordinator.can_admit_work(rev1.cell_id, "w1") is False

            snap_repeat_accepted = coordinator.reconcile_cell(rev1)
            assert snap_repeat_accepted is not None
            assert snap_repeat_accepted.state is CellReconcileState.DEGRADED
            assert snap_repeat_accepted.reason == "revision-conflict"

            rebuilt = coordinator.restart_cell_actor(rev1.cell_id)
            assert rebuilt is not None
            assert rebuilt.state is CellReconcileState.DEGRADED
            assert rebuilt.reason == "revision-conflict"
            assert rebuilt.revision == 1
            assert rebuilt.effective_revision == 1
            assert coordinator.can_admit_work(rev1.cell_id, "w1") is False
            assert effects.intents[-1].spec is not None
            assert effects.intents[-1].spec.model == "sonnet"

            rev2 = _agent_cell(
                aid,
                cell_members={"w1": {"kind": "claude", "model": "opus"}},
                revision=2,
            )
            snap2 = coordinator.reconcile_cell(rev2)
            assert snap2 is not None
            assert snap2.revision == 2
            assert snap2.effective_revision == 2
            assert snap2.reason != "revision-conflict"
        finally:
            coordinator.close()
            if host is not None:
                assert host.shutdown()


def test_actor_host_request_unexpected_exception_fails_closed(caplog, monkeypatch) -> None:
    aid = _agent_id()
    facts = DictLocalMemberFacts({(aid, "w1"): _facts(aid, "w1")})
    effects = _RecordingEffects()
    host = create_actor_host()
    coordinator = CellReconcileCoordinator(
        facts_port=facts, effects_port=effects, actor_host=host
    )
    try:
        rev1 = _agent_cell(aid, cell_members={"w1": {"kind": "claude"}}, revision=1)
        snap1 = coordinator.reconcile_cell(rev1)
        assert snap1 is not None
        intent = effects.intents[0]
        assert intent.spec is not None
        coordinator.complete_effect(
            MemberEffectCompletion(
                fence=intent.fence,
                attempt_id=intent.attempt_id,
                action=MemberEffectAction.ENSURE,
                succeeded=True,
                reported_digest=intent.spec.config_digest,
            )
        )
        wait_until(lambda: coordinator.can_admit_work(rev1.cell_id, "w1"))

        actor = coordinator._actors[rev1.cell_id]

        tell = type(actor).tell
        reached = []

        def explode(target, request, **options):
            if target.handle == actor.handle:
                reached.append(type(request.command).__name__)
                raise RuntimeError("unexpected actor failure")
            return tell(target, request, **options)

        monkeypatch.setattr(type(actor), "tell", explode)
        rev2 = _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "opus"}}, revision=2)
        assert coordinator.reconcile_cell(rev2) is None
        assert coordinator.begin_work(rev1.cell_id, "w1", "work-1") is False
        assert coordinator.finish_work(rev1.cell_id, "w1", "work-1") is False
        assert "unexpected actor failure" in caplog.text
        assert reached == ["ReconcileDocCommand", "BeginWorkCommand", "FinishWorkCommand"]
    finally:
        coordinator.close()
        assert host.shutdown()


def _complete(coordinator: CellReconcileCoordinator, intent: MemberEffectIntent) -> None:
    coordinator.complete_effect(
        MemberEffectCompletion(
            fence=intent.fence,
            attempt_id=intent.attempt_id,
            action=intent.action,
            succeeded=True,
            reported_digest=None if intent.spec is None or intent.action is MemberEffectAction.STOP
            else intent.spec.config_digest,
        )
    )


def test_a_restart_stop_carries_its_spec_and_the_ensure_carries_the_previous_one() -> None:
    aid = _agent_id()
    facts = _NoOpenWork({(aid, "w1"): _facts(aid, "w1")})
    effects = _RecordingEffects()
    coordinator = CellReconcileCoordinator(facts_port=facts, effects_port=effects)
    coordinator.reconcile_cell(
        _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "haiku"}}, revision=1)
    )
    first = effects.intents[-1]
    _complete(coordinator, first)

    coordinator.reconcile_cell(
        _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "opus"}}, revision=2)
    )
    stop = effects.intents[-1]
    assert stop.action is MemberEffectAction.STOP
    assert stop.spec is not None and stop.spec.model == "opus"
    _complete(coordinator, stop)

    ensure = effects.intents[-1]
    assert ensure.action is MemberEffectAction.ENSURE
    assert ensure.previous == first.spec


def test_a_removal_during_a_restart_stop_issues_a_real_stop() -> None:
    aid = _agent_id()
    facts = _NoOpenWork({(aid, "w1"): _facts(aid, "w1")})
    effects = _RecordingEffects()
    coordinator = CellReconcileCoordinator(facts_port=facts, effects_port=effects)
    coordinator.reconcile_cell(
        _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "haiku"}}, revision=1)
    )
    _complete(coordinator, effects.intents[-1])
    rev2 = _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "opus"}}, revision=2)
    coordinator.reconcile_cell(rev2)
    restart_stop = effects.intents[-1]
    assert restart_stop.spec is not None

    coordinator.reconcile_cell(_agent_cell(aid, members=(), revision=3))
    assert effects.intents[-1] is restart_stop
    _complete(coordinator, restart_stop)

    real_stop = effects.intents[-1]
    assert real_stop is not restart_stop
    assert real_stop.action is MemberEffectAction.STOP and real_stop.spec is None
    snapshot = coordinator.snapshot(rev2.cell_id)
    assert snapshot is not None and [member.name for member in snapshot.members] == ["w1"]
    _complete(coordinator, real_stop)
    snapshot = coordinator.snapshot(rev2.cell_id)
    assert snapshot is not None and snapshot.members == ()


def _kept(coordinator: CellReconcileCoordinator, intent: MemberEffectIntent) -> None:
    assert intent.spec is not None
    coordinator.complete_effect(
        MemberEffectCompletion(
            fence=intent.fence,
            attempt_id=intent.attempt_id,
            action=intent.action,
            succeeded=False,
            reported_digest=intent.spec.config_digest,
            error_code="MEMBER_NOT_READY",
            error_detail="harness acknowledged a different policy digest",
        )
    )


def test_a_member_kept_after_a_failed_ensure_stays_degraded_until_a_recheck_acknowledges_it(
) -> None:
    aid = _agent_id()
    facts = DictLocalMemberFacts({(aid, "w1"): _facts(aid, "w1"), (aid, "w2"): _facts(aid, "w2")})
    effects = _RecordingEffects()
    coordinator = CellReconcileCoordinator(facts_port=facts, effects_port=effects)
    rev1 = _agent_cell(aid, cell_members={"w1": {}}, revision=1)
    coordinator.reconcile_cell(rev1)
    ensure = effects.intents[-1]
    _kept(coordinator, ensure)
    snapshot = coordinator.snapshot(rev1.cell_id)
    assert snapshot is not None and snapshot.state is CellReconcileState.DEGRADED

    rev2 = _agent_cell(
        aid,
        members=(("w1", "harness"), ("w2", "harness")),
        cell_members={"w1": {}, "w2": {}},
        revision=2,
    )
    coordinator.reconcile_cell(rev2)
    assert [intent.fence.member for intent in effects.intents[1:]] == ["w2"]
    _complete(coordinator, effects.intents[-1])
    snapshot = coordinator.snapshot(rev2.cell_id)
    assert snapshot is not None and snapshot.state is CellReconcileState.DEGRADED
    w1 = next(member for member in snapshot.members if member.name == "w1")
    assert w1.admitting_work is False and w1.last_error is not None

    coordinator.reconcile_cell(rev2, recheck=("w1",))
    recheck = effects.intents[-1]
    assert recheck.fence.member == "w1" and recheck.action is MemberEffectAction.ENSURE
    _kept(coordinator, recheck)
    snapshot = coordinator.snapshot(rev2.cell_id)
    assert snapshot is not None and snapshot.state is CellReconcileState.DEGRADED

    coordinator.reconcile_cell(rev2, recheck=("w1",))
    _complete(coordinator, effects.intents[-1])
    snapshot = coordinator.snapshot(rev2.cell_id)
    assert snapshot is not None and snapshot.reason == "no-entry"
    assert all(member.admitting_work and member.last_error is None for member in snapshot.members)


@pytest.fixture
def readiness_only(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    connect = Mock(side_effect=AssertionError("readiness reached SQLite"))
    monkeypatch.setattr(sqlite3, "connect", connect)
    facts = Mock(spec=DictLocalMemberFacts)
    effects = Mock(spec=_RecordingEffects)
    host = create_actor_host()
    observer = SimpleQueue()
    coordinator = CellReconcileCoordinator(facts_port=facts, effects_port=effects, actor_host=host)
    try:
        monkeypatch.setattr(coordinator, "_readiness_observer", observer, raising=False)
        yield host, coordinator, observer
    finally:
        coordinator.close()
        assert host.shutdown()
        assert effects.mock_calls == []
        assert facts.mock_calls == []
        connect.assert_not_called()
        assert list(tmp_path.iterdir()) == []
        assert coordinator._last_cells == {}


def _readiness_probe(cell: Cell):
    from mobe.core.domain.cells.reconcile.requests import ActorReadinessProbe

    return ActorReadinessProbe(
        cell_id=cell.cell_id,
        agent_id=cell.binding.value,
        entity_token="entity-1",
        route_epoch=1,
        request_id="request-1",
        held_digest="held-1",
        members=frozenset(member.ref for member in cell.members),
    )


@pytest.mark.parametrize("restart, confirm_before_close", [("explicit", True), ("supervised", False)])
def test_native_readiness_reconfirms_without_renotifying_members_and_fences_close(
    readiness_only, monkeypatch: pytest.MonkeyPatch, restart: str, confirm_before_close: bool
) -> None:
    from mobe.core.domain.cells.reconcile.actor import _CellReconcileHandler

    host, coordinator, observer = readiness_only
    cell = _agent_cell(_agent_id(), members=(("w1", "harness"), ("w2", "harness")))
    probe = _readiness_probe(cell)
    poison = object()
    receipts = SimpleQueue()
    accept_receipt = coordinator._accept_actor_readiness
    dispatch = _CellReconcileHandler._dispatch

    def controlled_dispatch(handler, command):
        if command is poison:
            raise RuntimeError("restart the readiness handler")
        return dispatch(handler, command)

    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", controlled_dispatch)
    monkeypatch.setattr(coordinator, "_accept_actor_readiness", receipts.put_nowait)
    assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
    old = receipts.get(timeout=5.0)
    assert old.probe == probe and observer.empty()
    accept_receipt(old)
    for member in ("w1", "w2"):
        notice = observer.get_nowait()
        assert (notice.receipt, notice.member) == (old, member)
    assert coordinator._actor_readiness_receipt(cell.cell_id) == old
    assert observer.empty()
    if restart == "explicit":
        assert coordinator.restart_cell_actor(cell.cell_id) is not None
    else:
        actor = host.find("cell-reconcile", cell.cell_id)
        assert actor is not None and actor.tell(poison) is AdmissionResult.ACCEPTED

    current = receipts.get(timeout=5.0)
    assert current.probe == probe and current.actor_epoch != old.actor_epoch
    accept_receipt(old)
    other = _agent_cell(_agent_id("b"))
    for mismatch in (
        {"request_id": "other-request"}, {"route_epoch": 2},
        {"entity_token": "other-entity"}, {"held_digest": "other-hold"},
        {"agent_id": other.binding.value}, {"cell_id": other.cell_id},
        {"members": frozenset({"w1"})},
    ):
        accept_receipt(replace(current, probe=replace(probe, **mismatch)))
    for mismatch in ({"agent_id": other.binding.value}, {"cell_id": other.cell_id}):
        bad_entry = replace(probe, route_epoch=2, **mismatch)
        assert coordinator._probe_actor_readiness(bad_entry) is AdmissionResult.CLOSED
    assert host.find("cell-reconcile", other.cell_id) is None
    assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
    assert coordinator._actor_readiness_receipt(cell.cell_id) is None
    assert observer.empty()

    accept_receipt(current)
    assert coordinator._actor_readiness_receipt(cell.cell_id) == current
    accept_receipt(current)
    assert observer.empty()

    replacement = replace(probe, route_epoch=2, request_id="request-2", entity_token="entity-2")
    assert coordinator._probe_actor_readiness(replacement) is AdmissionResult.ACCEPTED
    receipt_at_close = receipts.get(timeout=5.0)
    assert receipt_at_close.probe == replacement
    accept_receipt(current)
    assert coordinator._probe_actor_readiness(probe) is AdmissionResult.CLOSED
    assert coordinator._actor_readiness_receipt(cell.cell_id) is None and observer.empty()
    if confirm_before_close:
        accept_receipt(receipt_at_close)
        assert coordinator._actor_readiness_receipt(cell.cell_id) == receipt_at_close
        for member in ("w1", "w2"):
            notice = observer.get_nowait()
            assert (notice.receipt, notice.member) == (receipt_at_close, member)
    else:
        assert coordinator._readiness[cell.cell_id].pending_members == probe.members
    coordinator.close()
    accept_receipt(receipt_at_close)
    assert coordinator._probe_actor_readiness(replacement) is AdmissionResult.CLOSED
    assert coordinator._actor_readiness_receipt(cell.cell_id) is None
    assert coordinator.snapshot(cell.cell_id) is None
    assert observer.empty()


@pytest.mark.parametrize("stop_times_out", [True, False])
def test_native_readiness_resolves_explicit_stop_on_same_probe_retry(
    readiness_only, monkeypatch: pytest.MonkeyPatch, stop_times_out: bool
) -> None:
    from mobe.core.domain.cells.reconcile.actor import _CellReconcileHandler

    host, coordinator, observer = readiness_only
    cell = _agent_cell(_agent_id(), members=(("w1", "harness"), ("w2", "harness")))
    probe = _readiness_probe(cell)
    park = object()
    parked = SimpleQueue()
    release_turn = threading.Event()
    stop_entered = threading.Event()
    allow_stop = threading.Event()
    stop_results = SimpleQueue()
    restart_results = SimpleQueue()
    dispatch = _CellReconcileHandler._dispatch

    def hold_turn(handler, command):
        if command is park:
            parked.put_nowait(handler.epoch)
            assert release_turn.wait(5.0)
            return None
        return dispatch(handler, command)

    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", hold_turn)
    actor = coordinator._ensure_actor(cell.cell_id)
    assert actor is not None
    stop = type(actor).stop

    def controlled_stop(target, timeout=1.0):
        if target.handle != actor.handle:
            return stop(target, timeout)
        stop_entered.set()
        assert allow_stop.wait(5.0)
        stopped = stop(target, 0.0 if stop_times_out else 5.0)
        stop_results.put_nowait(stopped)
        return stopped

    monkeypatch.setattr(type(actor), "stop", controlled_stop)
    worker = threading.Thread(
        target=lambda: restart_results.put_nowait(coordinator.restart_cell_actor(cell.cell_id)),
        daemon=True,
    )
    try:
        assert actor.tell(park) is AdmissionResult.ACCEPTED
        old_epoch = parked.get(timeout=5.0)
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
        assert actor.snapshot().queued == 1 and observer.empty()
        worker.start()
        assert stop_entered.wait(5.0)
        assert coordinator.restart_cell_actor(cell.cell_id) is None
        if stop_times_out:
            allow_stop.set()
            assert stop_results.get(timeout=5.0) is False
            assert restart_results.get(timeout=5.0) is None
            assert host.find("cell-reconcile", cell.cell_id).handle == actor.handle
            assert coordinator._probe_actor_readiness(
                replace(probe, held_digest="conflict")
            ) is AdmissionResult.CLOSED
            assert stop_results.empty()
            assert coordinator._probe_actor_readiness(probe) is AdmissionResult.CLOSED
        else:
            allow_stop.set()
            wait_until(lambda: actor.snapshot().state.value == "stopping")
        assert actor.snapshot().queued == 1
        assert coordinator._actor_readiness_receipt(cell.cell_id) is None and observer.empty()
        release_turn.set()
        if stop_times_out:
            wait_until(lambda: actor.snapshot().state.value == "stopped")
            assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
            _assert_new_readiness(coordinator, observer, probe, old_epoch)
        else:
            assert stop_results.get(timeout=5.0) is True
            rebuilt = restart_results.get(timeout=5.0)
            receipt = _assert_new_readiness(coordinator, observer, probe, old_epoch)
            assert rebuilt is not None and rebuilt.epoch == receipt.actor_epoch
            assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
            assert observer.empty()
        assert host.find("cell-reconcile", cell.cell_id).handle != actor.handle
    finally:
        allow_stop.set()
        release_turn.set()
        if worker.ident is not None:
            worker.join(5.0)
            assert not worker.is_alive()


@pytest.mark.parametrize("consume_before_timeout", [False, True])
@pytest.mark.parametrize("external_stop", [False, True], ids=["explicit-rebuild", "external-stop"])
def test_native_readiness_confirms_stop_after_blocked_supervision_factory(
    readiness_only, monkeypatch: pytest.MonkeyPatch, consume_before_timeout: bool, external_stop: bool
) -> None:
    from mobe.core.domain.cells.reconcile.actor import _CellReconcileHandler

    host, coordinator, observer = readiness_only
    cell = _agent_cell(_agent_id(), members=(("w1", "harness"), ("w2", "harness")))
    probe = _readiness_probe(cell)
    poison = object()
    constructing = threading.Event()
    finish_factory = threading.Event()
    supervised_built = threading.Event()
    receipts = SimpleQueue()
    stop_results = []
    make_factory = coordinator._make_factory
    dispatch = _CellReconcileHandler._dispatch
    accept_receipt = coordinator._accept_actor_readiness

    def wrap_factory(*args):
        build = make_factory(*args)
        first = True

        def factory():
            nonlocal first
            if first:
                first = False
                return build()
            constructing.set()
            assert finish_factory.wait(5.0)
            handler = build()
            supervised_built.set()
            return handler

        return factory

    def fail_turn(handler, command):
        if command is poison:
            raise RuntimeError("restart while the supervision factory is parked")
        return dispatch(handler, command)

    monkeypatch.setattr(coordinator, "_make_factory", wrap_factory)
    monkeypatch.setattr(coordinator, "_accept_actor_readiness", receipts.put_nowait)
    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", fail_turn)
    assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
    old = receipts.get(timeout=5.0)
    actor = host.find("cell-reconcile", cell.cell_id)
    assert actor is not None
    stop = type(actor).stop

    def time_out_first_stop(target, timeout=1.0):
        if target.handle != actor.handle:
            return stop(target, timeout)
        stopped = stop(target, timeout if stop_results else 0.0)
        stop_results.append(stopped)
        return stopped

    monkeypatch.setattr(type(actor), "stop", time_out_first_stop)
    try:
        if consume_before_timeout:
            accept_receipt(old)
            assert [(n.receipt, n.member) for n in (observer.get_nowait(), observer.get_nowait())] == [
                (old, "w1"), (old, "w2"),
            ]
        assert observer.empty() and actor.tell(poison) is AdmissionResult.ACCEPTED
        assert constructing.wait(5.0)
        if external_stop:
            assert actor.stop(0.0) is False
        else:
            assert coordinator.restart_cell_actor(cell.cell_id) is None
        assert stop_results == [False] and actor.snapshot().state.value == "stopping"
        assert host.find("cell-reconcile", cell.cell_id).handle == actor.handle
        assert coordinator._probe_actor_readiness(replace(probe, held_digest="conflict")) is AdmissionResult.CLOSED
        assert stop_results == [False] and coordinator._actor_readiness_receipt(cell.cell_id) is None

        finish_factory.set()
        assert supervised_built.wait(5.0)
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
        assert stop_results == [False, True] and actor.snapshot().state.value == "stopped"
        assert host.find("cell-reconcile", cell.cell_id).handle != actor.handle
        current = receipts.get(timeout=5.0)
        assert current.probe == probe and current.actor_epoch != old.actor_epoch
        accept_receipt(old)
        assert coordinator._actor_readiness_receipt(cell.cell_id) is None and observer.empty()
        accept_receipt(current)
        assert coordinator._actor_readiness_receipt(cell.cell_id) == current
        if not consume_before_timeout:
            _assert_new_readiness(coordinator, observer, probe, old.actor_epoch)
        assert observer.empty()
    finally:
        finish_factory.set()


def test_native_readiness_recovers_after_external_stop(readiness_only) -> None:
    host, coordinator, observer = readiness_only
    cell = _agent_cell(_agent_id(), members=(("w1", "harness"), ("w2", "harness")))
    probe = _readiness_probe(cell)
    assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
    first, second = observer.get(timeout=5.0), observer.get(timeout=5.0)
    assert (first.member, second.member) == ("w1", "w2") and first.receipt == second.receipt
    actor = host.find("cell-reconcile", cell.cell_id)
    assert actor is not None and actor.stop()
    assert coordinator._actor_readiness_receipt(cell.cell_id) is None
    assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
    wait_until(lambda: coordinator._actor_readiness_receipt(cell.cell_id) is not None)
    current = coordinator._actor_readiness_receipt(cell.cell_id)
    assert current.probe == probe and current.actor_epoch != first.receipt.actor_epoch
    assert host.find("cell-reconcile", cell.cell_id).handle != actor.handle and observer.empty()


def _assert_new_readiness(coordinator, observer, probe, old_epoch):
    first = observer.get(timeout=5.0)
    second = observer.get(timeout=5.0)
    assert (first.member, second.member) == ("w1", "w2")
    assert first.receipt == second.receipt == coordinator._actor_readiness_receipt(probe.cell_id)
    assert first.receipt.probe == probe and first.receipt.actor_epoch != old_epoch
    assert observer.empty()
    return first.receipt


def test_native_readiness_confirms_zero_members_without_launch_or_notice(readiness_only) -> None:
    _, coordinator, observer = readiness_only
    cell = _agent_cell(_agent_id(), members=())
    probe = _readiness_probe(cell)
    assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
    wait_until(lambda: coordinator._actor_readiness_receipt(cell.cell_id) is not None)
    assert coordinator._actor_readiness_receipt(cell.cell_id).probe == probe
    assert coordinator.snapshot(cell.cell_id) is None
    assert observer.empty()
