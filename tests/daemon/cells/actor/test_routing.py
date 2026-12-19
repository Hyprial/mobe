"""Cell terminal routing decisions, snapshot projection and next-hop envelopes (I5-4)."""

from __future__ import annotations

import pytest

from mobe.core.runtime.ports import HarnessDelivery
from mobe.core.app.runtime.cell_results import held_cell_origins
from mobe.core.domain.cells.actor.actor import CellActorCore, mint_epoch
from mobe.core.domain.cells.actor.contracts import CellActorState
from mobe.core.domain.cells.actor.routing import (
    CELL_RETIRED,
    CELL_WORK_REFUSED,
    CellTerminalAction,
    resolve_terminal_routing,
)
from mobe.core.domain.cells.actor.snapshot import CellActorSnapshot
from mobe.core.domain.cells.structure import StructureConnection
from mobe.core.app.composition.cell_delivery.headless import HeadlessCellDelivery
from tests.daemon.cells.actor.actor_support import Clock, agent_cell, agent_id


def _snapshot(
    *,
    state: CellActorState = CellActorState.ACTIVE,
    entry: str | None = "router",
    connections: tuple[StructureConnection, ...] = (
        StructureConnection("router", frozenset({"code"}), "coder"),
        StructureConnection("coder", frozenset({"review"}), "reviewer"),
    ),
    fail_open: str | None = "fallback",
    effective_revision: int = 1,
) -> CellActorSnapshot:
    return CellActorSnapshot(
        cell_id="c.route",
        epoch="ce-1",
        revision=1,
        effective_revision=effective_revision,
        entry_member=entry,
        state=state,
        connections=connections,
        fail_open=fail_open,
    )


def test_actor_core_snapshot_projects_connections_and_fail_open() -> None:
    actor = CellActorCore(cell_id="c.core", epoch=mint_epoch(), clock_ms=Clock())
    cell = agent_cell(
        agent_id(),
        harness=("router", "coder", "fallback"),
        params={
            "cell.entry": "router",
            "cell.connections": [{"from": "router", "on": "code", "to": "coder"}],
            "cell.failOpen": "fallback",
        },
    )
    assert actor.apply_document(cell)
    snapshot = actor.snapshot()
    assert snapshot.state is CellActorState.ACTIVE
    assert snapshot.connections == (
        StructureConnection("router", frozenset({"code"}), "coder"),
    )
    assert snapshot.fail_open == "fallback"


def test_resolve_next_follows_matching_connection_and_unknown_label_uses_fail_open() -> None:
    snapshot = _snapshot()

    matched = resolve_terminal_routing(
        snapshot, from_member="router", outcome="next", label="code", hop_index=0
    )
    assert matched.action is CellTerminalAction.HOP
    assert matched.member == "coder"
    assert matched.hop_index == 1
    assert matched.used_fail_open is False

    unknown = resolve_terminal_routing(
        snapshot,
        from_member="router",
        outcome="next",
        label="unrecognized-label",
        hop_index=1,
    )
    assert unknown.action is CellTerminalAction.HOP
    assert unknown.member == "fallback"
    assert unknown.hop_index == 2
    assert unknown.used_fail_open is True


def test_resolve_next_without_match_or_fail_open_becomes_done() -> None:
    snapshot = _snapshot(fail_open=None)
    decision = resolve_terminal_routing(
        snapshot, from_member="router", outcome="next", label="unmatched", hop_index=0
    )
    assert decision.action is CellTerminalAction.DONE
    assert decision.member is None


def test_resolve_refused_never_routes_even_with_connections_and_fail_open() -> None:
    snapshot = _snapshot()
    decision = resolve_terminal_routing(
        snapshot, from_member="router", outcome="refused", label="code", hop_index=0
    )
    assert decision.action is CellTerminalAction.REFUSED
    assert decision.reason == CELL_WORK_REFUSED
    assert decision.member is None


def test_resolve_empty_stays_pending_and_retired_uses_internal_cell_retired() -> None:
    empty_snapshot = _snapshot(state=CellActorState.EMPTY, entry=None, connections=(), fail_open=None)
    pending = resolve_terminal_routing(
        empty_snapshot, from_member="router", outcome="next", label="code", hop_index=0
    )
    assert pending.action is CellTerminalAction.PENDING

    missing = resolve_terminal_routing(
        None, from_member="router", outcome="next", label="code", hop_index=0
    )
    assert missing.action is CellTerminalAction.PENDING

    retired_snapshot = _snapshot(state=CellActorState.RETIRED)
    retired = resolve_terminal_routing(
        retired_snapshot, from_member="router", outcome="next", label="code", hop_index=0
    )
    assert retired.action is CellTerminalAction.RETIRED
    assert retired.reason == CELL_RETIRED


def test_resolve_done_completes_without_hop() -> None:
    done = resolve_terminal_routing(
        _snapshot(), from_member="router", outcome="done", hop_index=0
    )
    assert done.action is CellTerminalAction.DONE


def test_headless_port_builds_next_hop_envelope_with_incremented_hop_index() -> None:
    snapshot = _snapshot()
    port = HeadlessCellDelivery(
        lambda worker: "c.route" if worker in {"router", "coder"} else None,
        lambda cell_id: snapshot if cell_id == "c.route" else None,
    )
    first_delivery = HarnessDelivery(
        "m-1", "conv-1", "user:alice", "router", "payload"
    )
    first_envelope = port.headless_envelope("router", first_delivery)
    assert first_envelope is not None and first_envelope.hop_index == 0

    next_delivery = HarnessDelivery(
        "m-1::hop::1", "conv-1", "user:alice", "coder", "step output"
    )
    route = port.next_hop_route(
        "router",
        delivery=next_delivery,
        outcome="next",
        label="code",
        stamp=first_envelope.stamp,
        hop_index=first_envelope.hop_index,
    )
    assert route.action == "hop"
    assert route.envelope is not None
    assert route.envelope.hop_index == 1
    assert route.envelope.stamp.member == "coder"
    assert route.envelope.stamp.cell_id == "c.route"
    assert route.envelope.recipient == "coder"

    unknown_route = port.next_hop_route(
        "router",
        delivery=HarnessDelivery(
            "m-1::hop::2", "conv-1", "user:alice", "router", "step output"
        ),
        outcome="next",
        label="unknown-route-label",
        stamp=route.envelope.stamp,
        hop_index=route.envelope.hop_index,
    )
    assert unknown_route.action == "hop"
    assert unknown_route.used_fail_open is True
    assert unknown_route.envelope is not None
    assert unknown_route.envelope.hop_index == 2
    assert unknown_route.envelope.stamp.member == "fallback"

    with pytest.raises(TypeError, match="outcome"):
        resolve_terminal_routing(
            snapshot, from_member="router", outcome="bogus", label="code"
        )


@pytest.mark.parametrize("disposition", ["active", "rejected", "refused", "exception"])
def test_only_active_hops_withhold_the_original_from_dispatch(disposition):
    from types import SimpleNamespace

    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
    from mobe.core.app.runtime import DaemonEventBridge
    from mobe.core.app.runtime.cell_results import settle_cell_result
    from mobe.core.domain.messaging.dispatch.runtime.offers import DispatchOfferOutcome
    from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage

    root = InboxMessage(
        message_id="root", conversation_id="conv", sender="user", recipient="router",
        payload=b"{}", intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=1,
    )
    offered, completed, releases, exclusions = [], [], [], []

    def submit(actor, envelope, **kwargs):
        offered.append(envelope)
        if disposition == "exception":
            raise RuntimeError("dispatch failed")
        if disposition == "refused":
            return False
        if disposition == "rejected":
            completed.append(DispatchOfferOutcome(
                "operation", 1, actor, envelope.delivery_id, envelope.recipient,
                root, False, False, False,
            ))
        return True

    bridge = SimpleNamespace(
        _cell_delivery=HeadlessCellDelivery(lambda _: "c.route", lambda _: _snapshot()),
        _submit_envelope=submit,
        _release_origin_claims_if_present=releases.append,
        _release_origin_claims=releases.append,
        _dispatch_offers=SimpleNamespace(completed=lambda: tuple(completed)),
        _retry_batch_fetches=lambda: None,
        _pending_batch_fetches={},
        _drain_dispatch_offer_outcomes=lambda: DaemonEventBridge._drain_dispatch_offer_outcomes(bridge),
        _dispatch_actor_deliveries=lambda actor, pending: exclusions.append(pending) or 0,
        harnesses=SimpleNamespace(
            streaming_actors=lambda: ("router",),
            pending_result_delivery_ids=lambda: frozenset({"unrelated"}),
        ),
    )
    result = HarnessResult(
        root.message_id, root.recipient, HarnessResultStatus.COMPLETED,
        output="work", route_outcome="next", route_label="code",
    )
    if disposition == "exception":
        with pytest.raises(RuntimeError, match="dispatch failed"):
            settle_cell_result(bridge, root, result)
    else:
        settle_cell_result(bridge, root, result)
    assert len(offered) == 1
    DaemonEventBridge._dispatch_harness_deliveries(bridge)
    if disposition == "active":
        assert exclusions == [frozenset({"unrelated", "root"})]
        assert releases == []
    else:
        assert exclusions == [frozenset({"unrelated"})]
        assert releases == [("root",)]
        assert not bridge._active_cell_hops
        assert not held_cell_origins(bridge)


@pytest.fixture
def active_hop(tmp_path, request):
    import time

    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
    from mobe.core.runtime.agent.desired_state import DesiredStateStore
    from mobe.core.domain.messaging.inbox import (
        DeliveryLifecycle,
        InboxMessage,
        InboxService,
        MemoryDeliveryTransport,
    )
    from mobe.core.app.runtime import DaemonEventBridge

    class _Harnesses:
        def __init__(self) -> None:
            self.results: list[HarnessResult] = []
            self.dispatched: list[object] = []

        def drain_results(self) -> tuple[HarnessResult, ...]:
            drained, self.results = tuple(self.results), []
            return drained

        def dispatch(self, envelope: object) -> bool:
            self.dispatched.append(envelope)
            return True

        def streaming_actors(self) -> tuple[str, ...]:
            return ("router", "coder", "fallback")

    state_by_cell: dict[str, CellActorSnapshot] = {"c.route": _snapshot()}
    port = HeadlessCellDelivery(
        lambda worker: "c.route" if "router" in worker or worker in {"router", "coder", "fallback"} else None,
        lambda cid: state_by_cell.get(cid),
    )
    inbox = InboxService(
        tmp_path / "inbox.sqlite3", MemoryDeliveryTransport(), node_id="node-route"
    )
    try:
        harnesses = _Harnesses()
        bridge = DaemonEventBridge(
            state_dir=tmp_path,
            node_id="node-route",
            desired_state=DesiredStateStore(tmp_path / "desired-state.json"),
            transport=object(),  # type: ignore[arg-type]
            inbox=inbox,
            harnesses=harnesses,  # type: ignore[arg-type]
            presence=None,  # type: ignore[arg-type]
            delivery=None,  # type: ignore[arg-type]
            cell_delivery=port,
            harness_actor_uri=lambda name: f"agent:alice:node-route:{name}",
        )
        router_uri = "agent:alice:node-route:router"
        sender_uri = "agent:alice:node-route:asker"
        now_ms = int(time.time() * 1000)

        def seed(msg_id: str, *, intent: str = "event") -> None:
            assert inbox.receive(
                InboxMessage(
                    message_id=msg_id,
                    conversation_id="conv-1",
                    sender=sender_uri,
                    recipient=router_uri,
                    payload=b'{"message":"work"}',
                    intent=intent,
                    lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                    created_at_ms=now_ms,
                ),
                now_ms=now_ms,
            ).accepted

        seed("m-hop", intent=getattr(request, "param", "event"))
        harnesses.results.append(
            HarnessResult(
                "m-hop",
                router_uri,
                HarnessResultStatus.COMPLETED,
                output="pass to coder",
                route_outcome="next",
                route_label="code",
            )
        )
        bridge._complete_harness_results()
        assert len(harnesses.dispatched) == 1
        hop_env = harnesses.dispatched[-1]
        assert hop_env.hop_index == 1
        assert hop_env.stamp.member == "coder"
        assert [m.message_id for m in inbox.pending_messages(router_uri)] == ["m-hop"]
        assert bridge._dispatch_harness_deliveries() == 0
        assert harnesses.dispatched == [hop_env]
        yield bridge, hop_env, seed, state_by_cell
    finally:
        inbox.close()

@pytest.mark.parametrize("claimed", [True, False])
@pytest.mark.parametrize("forward", [True, False])
def test_no_reentry_during_hop_settlement_or_advance(active_hop, monkeypatch, claimed, forward):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus

    bridge, first, _, _ = active_hop
    reached, release = Event(), Event()
    owner = bridge._cell_delivery if forward else bridge
    method = "next_hop_route" if forward else "_fetch_completed_turn_origin"
    original = getattr(owner, method)

    def pause(*args, **kwargs):
        reached.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    def finish(envelope, handoff):
        result = HarnessResult(
            envelope.delivery_id, envelope.recipient, HarnessResultStatus.COMPLETED,
            output="review" if handoff else "done",
            route_outcome="next" if handoff else "done",
            route_label="review" if handoff else None,
        )
        if claimed:
            assert bridge._settle_claimed_result_member(result)
        else:
            bridge.harnesses.results.append(result)
            assert bridge._complete_harness_results() == int(not handoff)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as executor:
        patch.setattr(owner, method, pause)
        future = executor.submit(finish, first, forward)
        try:
            assert reached.wait(3)
            assert bridge._dispatch_harness_deliveries() == 0
            assert bridge.harnesses.dispatched == [first]
        finally:
            release.set()
            future.result(timeout=5)
    if forward:
        _, second = bridge.harnesses.dispatched
        assert second.hop_index == 2
        assert second.stamp.member == "reviewer"
        assert bridge._dispatch_harness_deliveries() == 0
        finish(second, False)
    assert not bridge._active_cell_hops
    assert not held_cell_origins(bridge)
    assert not bridge.inbox.pending_messages("agent:alice:node-route:router")


@pytest.mark.parametrize("claimed", [True, False])
def test_hop_settlement_retry_keeps_the_original_until_ack(active_hop, monkeypatch, claimed):
    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
    from mobe.core.domain.messaging.inbox import InboxAuthorityTimeout

    bridge, first, _, _ = active_hop
    result = HarnessResult(
        first.delivery_id, first.recipient, HarnessResultStatus.COMPLETED, output="done",
    )

    def timeout(_message):
        raise InboxAuthorityTimeout("defer ack")

    with monkeypatch.context() as patch:
        patch.setattr(bridge, "_fetch_completed_turn_origin", timeout)
        if claimed:
            assert not bridge._settle_claimed_result_member(result)
        else:
            bridge.harnesses.results.append(result)
            assert bridge._complete_harness_results() == 0
    assert bridge._dispatch_harness_deliveries() == 0
    if claimed:
        assert bridge._settle_claimed_result_member(result)
    else:
        assert bridge._complete_harness_results() == 1
    assert not bridge._active_cell_hops
    assert not bridge._pending_settle_results
    assert not bridge.inbox.pending_messages("agent:alice:node-route:router")


@pytest.mark.parametrize("claimed", [True, False])
@pytest.mark.parametrize("reason", ["observer", "authority", "refusal"])
def test_hop_failure_retries_only_its_settlement(active_hop, monkeypatch, claimed, reason):
    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
    from mobe.core.domain.messaging.inbox import InboxAuthorityUnavailable
    from mobe.kernel import AdmissionResult

    bridge, first, _, _ = active_hop
    status = HarnessResultStatus.COMPLETED if reason == "refusal" else HarnessResultStatus.FAILED
    result = HarnessResult(
        first.delivery_id, first.recipient, status,
        failure_code=None if reason == "refusal" else "PROVIDER_AUTHENTICATION_FAILED",
        route_outcome="refused" if reason == "refusal" else "done",
    )

    def unavailable(*args, **kwargs):
        raise InboxAuthorityUnavailable("defer terminal failure")

    with monkeypatch.context() as patch:
        if reason == "observer":
            patch.setattr(bridge, "_observe_blocking_failure", lambda *_: AdmissionResult.OVERLOADED)
        else:
            patch.setattr(bridge.inbox, "settle_harness_failure", unavailable)
        if claimed:
            assert not bridge._settle_claimed_result_member(result)
        else:
            bridge.harnesses.results.append(result)
            assert bridge._complete_harness_results() == 0
    assert bridge._dispatch_harness_deliveries() == 0
    assert bridge._pending_settle_results == {first.delivery_id: result}
    assert held_cell_origins(bridge) == {"m-hop"}
    if claimed:
        assert bridge._settle_claimed_result_member(result)
    else:
        assert bridge._complete_harness_results() == 1
    assert bridge.inbox.harness_failure_settlement("m-hop").terminal
    assert not bridge._active_cell_hops
    assert not bridge._pending_settle_results
    assert bridge.harnesses.dispatched == [first]


@pytest.mark.parametrize("active_hop", ["request"], indirect=True)
@pytest.mark.parametrize("claimed", [True, False])
@pytest.mark.parametrize("timeout", [True, False])
def test_hop_answer_retry_keeps_member_identity(active_hop, monkeypatch, claimed, timeout):
    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
    from mobe.core.domain.messaging.inbox import InboxAuthorityTimeout

    bridge, first, _, _ = active_hop
    result = HarnessResult(first.delivery_id, first.recipient, HarnessResultStatus.COMPLETED, output="ok")
    monkeypatch.setattr(bridge, "_mechanism_is_python_worker", lambda _: True)
    submissions = []

    def confirm(original, reply):
        submissions.append((original.message_id, reply.message_id))
        if len(submissions) == 1:
            if timeout:
                raise InboxAuthorityTimeout("delayed answer")
            return False
        return bridge.inbox.ack(original.recipient, original.message_id).acknowledged

    monkeypatch.setattr(bridge, "_confirm_mechanism_answer", confirm)
    if claimed:
        assert not bridge._settle_claimed_result_member(result)
    else:
        bridge.harnesses.results.append(result)
        assert bridge._complete_harness_results() == 0
    assert bridge._pending_settle_results == {first.delivery_id: result}
    assert held_cell_origins(bridge) == {"m-hop"}
    assert bridge._dispatch_harness_deliveries() == 0
    if claimed:
        assert bridge._settle_claimed_result_member(result)
    else:
        assert bridge._complete_harness_results() == 1
    assert len(submissions) == 2
    assert submissions[0] == submissions[1]
    assert submissions[0][0] == "m-hop"
    assert not bridge._active_cell_hops
    assert not bridge._pending_settle_results
    assert bridge.harnesses.dispatched == [first]


@pytest.mark.parametrize("claimed", [True, False])
@pytest.mark.parametrize("reused", [True, False])
def test_retired_hop_failure_releases_only_its_own_claim(active_hop, claimed, reused):
    from dataclasses import replace

    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus

    bridge, first, _, _ = active_hop
    step = bridge._active_cell_hops[first.delivery_id]
    root = step.original
    bridge._record_origin_claims((root.message_id,), "router", 41)
    bridge._active_cell_hops[first.delivery_id] = replace(step, origin_claim=("router", 41))
    inbox = bridge.inbox
    result = HarnessResult(
        first.delivery_id, first.recipient, HarnessResultStatus.FAILED,
        failure_code="HARNESS_TRANSIENT_FAILURE",
    )

    def settle(delivery_id, now):
        return inbox.settle_harness_failure(
            root.recipient, root.message_id, result.failure_code, permanent=False,
            max_attempts=3, backoff_ms=(100,), delivery_id=delivery_id, now_ms=now,
        )

    now = root.created_at_ms
    if reused:
        assert settle(first.delivery_id, now + 1).attempts == 1
    assert inbox.ack(root.recipient, root.message_id).acknowledged
    if reused:
        assert inbox.receive(root, now_ms=now + 90_000_000).accepted
        fresh = settle("fresh-step", now + 90_000_001)
        assert fresh.cycle == 2 and fresh.attempts == 1
        bridge._record_origin_claims((root.message_id,), "router", 42)
    if claimed:
        assert bridge._settle_claimed_result_member(result)
    else:
        bridge.harnesses.results.append(result)
        assert bridge._complete_harness_results() == 1
    assert not bridge._active_cell_hops
    assert not bridge._pending_settle_results
    assert first.delivery_id not in bridge._inflight
    if reused:
        assert bridge._origin_claim_seqs[root.message_id] == ("router", 42)
        assert inbox.harness_failure_settlement(root.message_id) == fresh
        assert inbox.pending_messages(root.recipient) == (root,)
    else:
        assert inbox.harness_failure_settlement(root.message_id) is None
        assert root.message_id not in bridge._origin_claim_seqs


def test_new_hop_execution_has_a_distinct_id_even_on_the_same_step(active_hop):
    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
    from mobe.core.app.runtime.cell_results import _next_hop_delivery

    bridge, first, _, _ = active_hop
    state = bridge._active_cell_hops[first.delivery_id]
    result = HarnessResult(
        state.original.message_id, first.recipient, HarnessResultStatus.COMPLETED, output="pass to coder"
    )
    next_execution = _next_hop_delivery(bridge, state.original, result, first.hop_index)
    assert next_execution.delivery_id != first.delivery_id
    assert next_execution.conversation_id == state.original.conversation_id
    assert next_execution.recipient == state.original.recipient
    assert first.recipient == state.stamp.member


@pytest.mark.parametrize("claimed", [True, False])
def test_hop_failure_lost_reply_counts_attempt_once(active_hop, monkeypatch, claimed):
    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
    from mobe.core.domain.messaging.inbox import InboxAuthorityTimeout

    bridge, first, _, _ = active_hop
    result = HarnessResult(
        first.delivery_id, first.recipient, HarnessResultStatus.FAILED,
        failure_code="HARNESS_TRANSIENT_FAILURE",
    )
    commit = bridge.inbox.settle_harness_failure

    def lose_receipt(*args, **kwargs):
        commit(*args, **kwargs)
        raise InboxAuthorityTimeout("failure committed before timeout")

    with monkeypatch.context() as patch:
        patch.setattr(bridge.inbox, "settle_harness_failure", lose_receipt)
        if claimed:
            assert not bridge._settle_claimed_result_member(result)
        else:
            bridge.harnesses.results.append(result)
            assert bridge._complete_harness_results() == 0
    assert held_cell_origins(bridge) == {"m-hop"}
    assert bridge._dispatch_harness_deliveries() == 0
    prior = bridge._active_cell_hops[first.delivery_id]
    bridge._active_cell_hops[first.delivery_id] = type(prior)(
        original=prior.original, hop_index=prior.hop_index, stamp=prior.stamp,
        root_sender=prior.root_sender, root_recipient=prior.root_recipient,
    )
    if claimed:
        assert bridge._settle_claimed_result_member(result)
    else:
        assert bridge._complete_harness_results() == 1
    failure = bridge.inbox.harness_failure_settlement("m-hop")
    assert failure.attempts == 1
    assert not failure.terminal
    assert not bridge._active_cell_hops
    assert not bridge._pending_settle_results


def test_runtime_bridge_routes_hops_handles_empty_retired_and_refused(active_hop) -> None:
    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus

    bridge, hop_env, seed, state_by_cell = active_hop
    harnesses, inbox = bridge.harnesses, bridge.inbox
    router_uri = "agent:alice:node-route:router"

    harnesses.results.append(
        HarnessResult(
            hop_env.delivery_id,
            "coder",
            HarnessResultStatus.COMPLETED,
            output="all good",
            route_outcome="done",
        )
    )
    assert bridge._complete_harness_results() >= 1
    assert [m.message_id for m in inbox.pending_messages(router_uri)] == []

    seed("m-refused")
    harnesses.results.append(
        HarnessResult(
            "m-refused",
            router_uri,
            HarnessResultStatus.COMPLETED,
            route_outcome="refused",
        )
    )
    bridge._complete_harness_results()
    settlement = inbox.harness_failure_settlement("m-refused")
    assert settlement is not None
    assert settlement.terminal is True
    assert settlement.terminal_reason == CELL_WORK_REFUSED
    assert len(harnesses.dispatched) == 1

    seed("m-empty")
    state_by_cell["c.route"] = _snapshot(
        state=CellActorState.EMPTY, entry=None, connections=(), fail_open=None
    )
    harnesses.results.append(
        HarnessResult(
            "m-empty",
            router_uri,
            HarnessResultStatus.COMPLETED,
            route_outcome="next",
            route_label="code",
        )
    )
    bridge._complete_harness_results()
    assert [m.message_id for m in inbox.pending_messages(router_uri)] == ["m-empty"]
    assert inbox.harness_failure_settlement("m-empty") is None

    seed("m-retired")
    state_by_cell["c.route"] = _snapshot(state=CellActorState.RETIRED)
    harnesses.results.append(
        HarnessResult(
            "m-retired",
            router_uri,
            HarnessResultStatus.COMPLETED,
            route_outcome="next",
            route_label="code",
        )
    )
    bridge._complete_harness_results()
    retired_settlement = inbox.harness_failure_settlement("m-retired")
    assert retired_settlement is not None
    assert retired_settlement.terminal is True
    assert retired_settlement.terminal_reason == CELL_RETIRED

    state_by_cell["c.route"] = _snapshot()
    seed("m-claimed")
    assert bridge._settle_claimed_result_member(
        HarnessResult(
            "m-claimed",
            router_uri,
            HarnessResultStatus.COMPLETED,
            output="to fallback",
            route_outcome="next",
            route_label="unknown-via-claimed",
        )
    )
    claimed_env = harnesses.dispatched[-1]
    assert claimed_env.hop_index == 1
    assert claimed_env.stamp.member == "fallback"
    assert bridge._settle_claimed_result_member(
        HarnessResult(
            claimed_env.delivery_id,
            "fallback",
            HarnessResultStatus.COMPLETED,
            output="done",
            route_outcome="done",
        )
    )
    assert [m.message_id for m in inbox.pending_messages(router_uri)] == ["m-empty"]


def test_runtime_bridge_next_without_cell_delivery_port_fails_closed_pending(
    tmp_path,
) -> None:
    import time

    from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
    from mobe.core.runtime.agent.desired_state import DesiredStateStore
    from mobe.core.domain.messaging.inbox import (
        DeliveryLifecycle,
        InboxMessage,
        InboxService,
        MemoryDeliveryTransport,
    )
    from mobe.core.app.runtime import DaemonEventBridge

    class _Harnesses:
        def __init__(self) -> None:
            self.results: list[HarnessResult] = []

        def drain_results(self) -> tuple[HarnessResult, ...]:
            drained, self.results = tuple(self.results), []
            return drained

        def streaming_actors(self) -> tuple[str, ...]:
            return ("router",)

    class _PortWithoutRoute:
        def headless_envelope(self, worker: str, delivery: object) -> None:
            return None

        def steer_envelope(self, stamp: object, delivery_id: str) -> None:
            return None

    router_uri = "agent:alice:node-fc:router"
    sender_uri = "agent:alice:node-fc:asker"
    inbox = InboxService(
        tmp_path / "inbox.sqlite3", MemoryDeliveryTransport(), node_id="node-fc"
    )
    try:
        now_ms = int(time.time() * 1000)

        def seed(msg_id: str) -> InboxMessage:
            msg = InboxMessage(
                message_id=msg_id,
                conversation_id="conv-1",
                sender=sender_uri,
                recipient=router_uri,
                payload=b'{"message":"work"}',
                intent="event",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                created_at_ms=now_ms,
            )
            assert inbox.receive(msg, now_ms=now_ms).accepted
            return msg

        for port_label, port in (
            ("none", None),
            ("no-next-hop", _PortWithoutRoute()),
        ):
            harnesses = _Harnesses()
            bridge = DaemonEventBridge(
                state_dir=tmp_path,
                node_id="node-fc",
                desired_state=DesiredStateStore(tmp_path / "desired-state.json"),
                transport=object(),  # type: ignore[arg-type]
                inbox=inbox,
                harnesses=harnesses,  # type: ignore[arg-type]
                presence=None,  # type: ignore[arg-type]
                delivery=None,  # type: ignore[arg-type]
                cell_delivery=port,  # type: ignore[arg-type]
            )
            drain_id = f"m-drain-{port_label}"
            claim_id = f"m-claim-{port_label}"
            drain_msg = seed(drain_id)
            claim_msg = seed(claim_id)
            assert bridge._claim_scalar_origin("router", drain_msg)
            assert bridge._claim_scalar_origin("router", claim_msg)

            harnesses.results.append(
                HarnessResult(
                    drain_id,
                    router_uri,
                    HarnessResultStatus.COMPLETED,
                    output="next output",
                    route_outcome="next",
                    route_label="code",
                )
            )
            assert bridge._complete_harness_results() == 0
            assert bridge._settle_claimed_result_member(
                HarnessResult(
                    claim_id,
                    router_uri,
                    HarnessResultStatus.COMPLETED,
                    output="next output",
                    route_outcome="next",
                    route_label="code",
                )
            )

            pending_ids = {m.message_id for m in inbox.pending_messages(router_uri)}
            assert drain_id in pending_ids
            assert claim_id in pending_ids
            assert inbox.harness_failure_settlement(drain_id) is None
            assert inbox.harness_failure_settlement(claim_id) is None
            assert bridge._claim_scalar_origin("router", drain_msg)
            assert bridge._claim_scalar_origin("router", claim_msg)
            bridge._release_origin_claims_if_present((drain_id, claim_id))

        with pytest.raises(ValueError, match="route_label"):
            HarnessResult(
                "m-bad-next",
                router_uri,
                HarnessResultStatus.COMPLETED,
                route_outcome="next",
                route_label=None,
            )
    finally:
        inbox.close()
