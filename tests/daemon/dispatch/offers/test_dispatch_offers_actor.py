from __future__ import annotations

import threading

import pytest

from mobe.kernel import ActorCell, AdmissionResult
from mobe.kernel import EffectCompleted
from mobe.core.runtime.ports import HarnessDelivery
from mobe.core.domain.cells.actor.contracts import CellDispatchEnvelope, CellDispatchStamp
from mobe.core.domain.messaging.dispatch.runtime.offers import (
    DispatchAgentTimeout,
    DispatchOfferCoordinator,
    DispatchOffer,
)
from mobe.core.domain.messaging.inbox.contracts.api import DeliveryLifecycle, InboxMessage


def _offer(worker: str) -> tuple[CellDispatchEnvelope, InboxMessage]:
    delivery = HarnessDelivery(
        f"delivery-{worker}", f"conversation-{worker}",
        "agent:owner:node:sender", worker, "work",
    )
    envelope = CellDispatchEnvelope(
        stamp=CellDispatchStamp(
            "c.test", worker, "ce-1", 1, (delivery.delivery_id,)
        ),
        input=delivery,
    )
    message = InboxMessage(
        message_id=delivery.delivery_id,
        conversation_id=delivery.conversation_id,
        sender=delivery.sender,
        recipient=worker,
        payload=b'{"message":"work"}',
        intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=1,
    )
    return envelope, message


@pytest.mark.parametrize("actor_mode", [True, False])
def test_cell_hops_report_late_admission_and_execution_refusals(actor_host, actor_mode):
    from dataclasses import replace
    from types import SimpleNamespace

    from mobe.core.app.runtime import DaemonEventBridge

    entered = threading.Event()
    release = threading.Event()
    calls = []

    def dispatch(worker, delivery):
        calls.append(delivery.delivery_id)
        entered.set()
        assert release.wait(3)
        return False

    owner = DispatchOfferCoordinator(dispatch, actor_host=actor_host)
    bridge = SimpleNamespace(
        _dispatch_offers=owner, _actor_mode=actor_mode, _dispatch_agent_timeout_ms=20,
    )

    def submit(worker):
        base, message = _offer(worker)
        delivery = replace(base.input, delivery_id=f"{message.message_id}::hop::1")
        stamp = replace(base.stamp, member="coder", origin_message_ids=(delivery.delivery_id,))
        hop = replace(base, stamp=stamp, input=delivery, hop_index=1)
        return DaemonEventBridge._submit_envelope(
            bridge, "coder", hop, original=message, retry=False, notice=False,
        )

    try:
        assert submit("first")
        assert entered.wait(1)
        assert submit("second")
        refused, = owner.completed()
        assert not refused.accepted
        assert refused.delivery_id == "delivery-second::hop::1"
        assert refused.original.message_id == "delivery-second"
        release.set()
        assert owner.drain(2)
        late, = owner.completed()
        assert not late.accepted
        assert late.delivery_id == "delivery-first::hop::1"
        assert late.original.message_id == "delivery-first"
        assert calls == ["delivery-first::hop::1"]
    finally:
        release.set()
        owner.close(3)


def test_tracked_hop_slot_is_bounded_until_outcome_is_collected(actor_host):
    owner = DispatchOfferCoordinator(lambda *_: True, capacity=1, actor_host=actor_host)
    first, a = _offer("first")
    second, b = _offer("second")
    try:
        assert owner.offer_tracked("first", first, original=a)
        assert owner.drain(2)
        assert not owner.offer_tracked("second", second, original=b)
        accepted, = owner.completed()
        assert accepted.accepted
        assert accepted.original == a
        assert owner.offer_tracked("second", second, original=b)
        assert owner.drain(2)
        next_accepted, = owner.completed()
        assert next_accepted.accepted
        assert next_accepted.original == b
        assert owner.completed() == ()
    finally:
        owner.close(3)


def test_ordinary_and_tracked_dispatch_use_the_same_bounded_slot(actor_host):
    owner = DispatchOfferCoordinator(lambda *_: True, capacity=1, actor_host=actor_host)
    ordinary, first = _offer("ordinary")
    hop, second = _offer("continuation")
    try:
        assert owner.offer("ordinary", ordinary, original=first, retry=False, notice=False)
        assert owner.drain(2)
        assert not owner.offer_tracked("continuation", hop, original=second)
        accepted, = owner.completed()
        assert accepted.original == first
        assert owner.offer_sync(
            "ordinary", ordinary, original=first, retry=False, notice=False, timeout_ms=1000,
        )
        assert owner.offer_tracked("continuation", hop, original=second)
        assert owner.drain(2)
        assert not owner.offer("ordinary", ordinary, original=first, retry=False, notice=False)
        assert owner.projection().completed == 1
        accepted, = owner.completed()
        assert accepted.original == second
    finally:
        owner.close(3)


def test_one_worker_block_does_not_hold_another_and_close_is_fenced(actor_host) -> None:
    entered = threading.Event()
    release = threading.Event()
    second = threading.Event()

    def dispatch(worker: str, _delivery: HarnessDelivery) -> bool:
        if worker == "worker-a":
            entered.set()
            assert release.wait(2)
        else:
            second.set()
        return True

    owner = DispatchOfferCoordinator(dispatch, workers=2, actor_host=actor_host)
    a, a_message = _offer("worker-a")
    b, b_message = _offer("worker-b")
    assert owner.offer("worker-a", a, original=a_message, retry=False, notice=False)
    assert entered.wait(1)
    assert not owner.offer("worker-a", a, original=a_message, retry=False, notice=False)
    assert owner.offer("worker-b", b, original=b_message, retry=False, notice=False)
    assert second.wait(1)
    assert not owner.close(0.02)
    release.set()
    assert owner.drain(2)
    outcomes = owner.completed()
    assert {item.delivery_id for item in outcomes} == {
        "delivery-worker-a", "delivery-worker-b"
    }
    assert owner.close(2)


def test_an_offer_payload_reports_envelope_identity(actor_host) -> None:
    seen: list[DispatchOffer] = []

    owner = DispatchOfferCoordinator(
        lambda _worker, envelope: seen.append(envelope) or True,
        actor_host=actor_host,
    )
    delivery, message = _offer("identity")
    try:
        assert owner.offer(
            "identity", delivery, original=message,
            retry=False, notice=False,
        )
        assert owner.drain(2)
        outcomes = owner.completed()
        assert len(outcomes) == 1
        assert outcomes[0].delivery_id == "delivery-identity"
        assert outcomes[0].recipient == "identity"
        assert outcomes[0].message_ids == ()
        assert seen[0] is delivery
        assert seen[0].delivery_id == "delivery-identity"
        assert seen[0].stamp.origin_message_ids == ("delivery-identity",)
    finally:
        assert owner.close(2)


def test_lost_accepted_completion_replays_without_repeating_offer(actor_host, monkeypatch) -> None:
    original_tell = ActorCell.tell
    lost = False

    def tell(cell, command):
        nonlocal lost
        if isinstance(command, EffectCompleted) and not lost:
            lost = True
            return AdmissionResult.ACCEPTED
        return original_tell(cell, command)

    monkeypatch.setattr(ActorCell, "tell", tell)
    calls: list[str] = []
    owner = DispatchOfferCoordinator(
        lambda worker, _delivery: calls.append(worker) or True,
        actor_host=actor_host,
    )
    delivery, message = _offer("worker-a")
    assert owner.offer("worker-a", delivery, original=message, retry=False, notice=False)
    assert owner.drain(2)
    outcomes = owner.completed()
    assert len(outcomes) == 1 and outcomes[0].accepted
    assert calls == ["worker-a"]
    assert lost
    assert owner.close(2)


def test_four_hung_dispatches_do_not_starve_a_healthy_worker(actor_host) -> None:
    entered = {f"hung{index}": threading.Event() for index in range(4)}
    release = threading.Event()
    healthy = threading.Event()

    def dispatch(worker: str, _delivery: HarnessDelivery) -> bool:
        if worker in entered:
            entered[worker].set()
            release.wait(10)
        else:
            healthy.set()
        return True

    owner = DispatchOfferCoordinator(dispatch, actor_host=actor_host)
    try:
        for index in range(4):
            delivery, message = _offer(f"hung{index}")
            with pytest.raises(DispatchAgentTimeout):
                owner.offer_sync(
                    f"hung{index}",
                    delivery,
                    original=message,
                    retry=False,
                    notice=False,
                    timeout_ms=20,
                )
        for event in entered.values():
            assert event.wait(5)
        delivery, message = _offer("healthy")
        assert owner.offer_sync(
            "healthy",
            delivery,
            original=message,
            retry=False,
            notice=False,
            timeout_ms=1_500,
        )
        assert healthy.wait(0.5)
    finally:
        release.set()
        assert owner.close(2)



def test_base_exception_completion_releases_the_active_slot(actor_host) -> None:
    def dispatch(_worker: str, _delivery: HarnessDelivery) -> bool:
        raise SystemExit("adapter exit")

    owner = DispatchOfferCoordinator(dispatch, actor_host=actor_host)
    delivery, message = _offer("one")
    try:
        assert owner.offer_sync(
            "one",
            delivery,
            original=message,
            retry=False,
            notice=False,
            timeout_ms=1_500,
        ) is False
        assert owner._effects.snapshot().outstanding == 0
        assert owner.active("one") is None
    finally:
        owner._active.clear()
        owner._active_since.clear()
        assert owner.close(2)


def test_idle_worker_lanes_are_reclaimed(actor_host) -> None:
    owner = DispatchOfferCoordinator(lambda _worker, _delivery: True, actor_host=actor_host)
    try:
        for index in range(20):
            worker = f"worker-{index}"
            delivery, message = _offer(worker)
            assert owner.offer_sync(
                worker,
                delivery,
                original=message,
                retry=False,
                notice=False,
                timeout_ms=1_000,
            )
        assert owner._effects._lanes == {}
    finally:
        assert owner.close(2)

def test_a_bare_delivery_is_not_a_production_offer_payload() -> None:
    delivery = HarnessDelivery("bare", "c", "s", "w", "work")
    envelope = CellDispatchEnvelope(
        stamp=CellDispatchStamp("c.test", "w", "ce-1", 1, ("bare",)),
        input=delivery,
    )
    assert isinstance(envelope, CellDispatchEnvelope)
    assert envelope.stamp.origin_message_ids == ("bare",)
    assert envelope.message_ids == ()


def test_acknowledge_drain_does_not_join_effect_lane_inside_turn() -> None:
    from pathlib import Path
    from mobe.core.engine import turn_observer
    from mobe.core.engine.port.host import create_actor_host
    from tests.support.turn_guard import TurnGuard

    root = Path(__file__).resolve().parents[4]
    previous_wrapper = turn_observer._wrapper
    guard = TurnGuard(root, threshold=0.0)
    guard.install()
    host = create_actor_host()
    owner = None
    try:
        owner = DispatchOfferCoordinator(
            lambda _worker, _delivery: True,
            workers=2,
            actor_host=host,
        )
        for index in range(6):
            worker = f"worker-{index}"
            delivery, message = _offer(worker)
            assert owner.offer_sync(
                worker,
                delivery,
                original=message,
                retry=False,
                notice=False,
                timeout_ms=2_000,
            )
        assert guard.turns.get("dispatch-offers", 0) >= 6
        effect_close_hits = [
            (key, entry[0], round(entry[2], 6))
            for key, entry in guard.sites.items()
            if key[0] == "dispatch-offers"
            and key[2] == "EffectLane.close"
            and key[3] == "Thread.join"
        ]
        assert effect_close_hits == [], f"in-turn EffectLane.close join recorded: {effect_close_hits}"
    finally:
        if owner is not None:
            assert owner.close(2.0)
        host.shutdown(2.0)
        guard.uninstall()
        if previous_wrapper is not None:
            turn_observer.install(previous_wrapper)


def test_close_joins_retired_worker_lanes(actor_host) -> None:
    import time

    owner = DispatchOfferCoordinator(
        lambda _worker, _delivery: True,
        workers=2,
        actor_host=actor_host,
    )
    created_lanes = []
    real_effect_lane = actor_host.effect_lane

    def tracked_effect_lane(*args, **kwargs):
        lane = real_effect_lane(*args, **kwargs)
        lane.stopped = lambda: False
        created_lanes.append(lane)
        return lane

    owner._effects._actor_host = type(
        "_TrackedHost",
        (),
        {"effect_lane": staticmethod(tracked_effect_lane)},
    )()
    joined_lanes = []
    try:
        for index in range(3):
            worker = f"worker-{index}"
            delivery, message = _offer(worker)
            assert owner.offer_sync(
                worker,
                delivery,
                original=message,
                retry=False,
                notice=False,
                timeout_ms=2_000,
            )
        assert owner._effects._lanes == {}
        assert len(created_lanes) == 3
        for lane in created_lanes:
            real_close = lane.close

            def wrap_close(timeout=1.0, _lane=lane, _real=real_close):
                joined_lanes.append(_lane)
                return _real(timeout)

            lane.close = wrap_close
        assert owner.close(2.0)
        assert set(joined_lanes) == set(created_lanes)
        deadline = time.monotonic() + 2.0
        while any(
            thread.is_alive()
            for lane in created_lanes
            for thread in lane._threads
        ) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert [
            thread.name
            for lane in created_lanes
            for thread in lane._threads
            if thread.is_alive()
        ] == []
    finally:
        owner.close(2.0)


def test_retired_worker_lanes_are_pruned_and_bounded() -> None:
    import time
    from pathlib import Path
    from mobe.core.engine import turn_observer
    from mobe.core.engine.port.host import create_actor_host
    from tests.support.turn_guard import TurnGuard

    root = Path(__file__).resolve().parents[4]
    previous_wrapper = turn_observer._wrapper
    guard = TurnGuard(root, threshold=0.0)
    guard.install()
    host = create_actor_host()
    owner = None
    try:
        owner = DispatchOfferCoordinator(
            lambda _worker, _delivery: True,
            workers=1,
            actor_host=host,
        )
        rounds = 50
        for index in range(rounds):
            worker = f"worker-{index}"
            delivery, message = _offer(worker)
            assert owner.offer_sync(
                worker,
                delivery,
                original=message,
                retry=False,
                notice=False,
                timeout_ms=2_000,
            )
            retired = tuple(owner._effects._retired)
            deadline = time.monotonic() + 2.0
            while any(
                thread.is_alive()
                for lane in retired
                for thread in lane._threads
            ) and time.monotonic() < deadline:
                time.sleep(0.002)
        assert owner._effects._lanes == {}
        assert len(owner._effects._retired) <= 1, (
            f"_retired grew unboundedly: {len(owner._effects._retired)}"
        )
        effect_close_hits = [
            (key, entry[0], round(entry[2], 6))
            for key, entry in guard.sites.items()
            if key[0] == "dispatch-offers"
            and key[3] == "Thread.join"
        ]
        assert effect_close_hits == [], f"in-turn join recorded: {effect_close_hits}"
    finally:
        if owner is not None:
            assert owner.close(2.0)
        host.shutdown(2.0)
        guard.uninstall()
        if previous_wrapper is not None:
            turn_observer.install(previous_wrapper)

