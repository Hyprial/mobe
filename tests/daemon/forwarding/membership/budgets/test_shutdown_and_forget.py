"""Every membership operation the daemon sends must pass the wire gate.

Decision (2026-12-10): ``tailnet-shutdown`` and ``tailnet-forget`` are declared
in the membership budget table, documented in ``contract/tailcat-admission``
and implemented by the sidecar, but were missing from the wire's operation
table, so a confirmed ``org delete`` marked the org deleted and then failed
with ``BAD_REQUEST`` before the tailnet was closed. The tests go through the
real gate instead of the test double that answers these operations directly.
"""
from __future__ import annotations

import pytest

from mobe.core.edge.services.forwarding.membership import wire
from mobe.core.edge.services.forwarding.policy import MEMBERSHIP_BUDGETS, ForwardingSidecarError

from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire

SHUTDOWN = {
    "operationId": "delete-org-1",
    "tailnetId": "tailnet-a",
    "expectedRevision": 3,
    "confirmed": True,
    "reason": "org-delete",
}
FORGET = {"operationId": "forget-delete-org-1", "tailnetId": "tailnet-a", "orgDeleted": True}


def _wire(monkeypatch):
    """A controller whose real gate is reached and whose sent frames are also kept."""
    controller = fake_wire(monkeypatch, [0.0])
    frames: list[dict] = []
    forward = controller._send
    controller._send = lambda payload: (forward(payload), frames.append(dict(payload)))[0]
    return controller, frames


@pytest.mark.parametrize("op,params", [("tailnet-shutdown", SHUTDOWN), ("tailnet-forget", FORGET)])
def test_the_deletion_operations_pass_the_wire_gate_with_their_params(monkeypatch, op, params):
    controller, frames = _wire(monkeypatch)
    assert controller.membership_request(op, params) == {"ok": True}
    assert len(frames) == 1
    assert frames[0]["op"] == op
    assert frames[0]["params"] == params


def test_an_unknown_operation_is_still_refused_without_being_sent(monkeypatch):
    controller, frames = _wire(monkeypatch)
    with pytest.raises(ForwardingSidecarError) as caught:
        controller.membership_request("tailnet-explode", SHUTDOWN)
    assert caught.value.code == "BAD_REQUEST"
    assert frames == []


def test_every_sidecar_operation_with_a_budget_is_admitted_by_the_wire() -> None:
    sent_to_the_sidecar = {op for op, budget in MEMBERSHIP_BUDGETS.items() if op in budget.legs}
    assert {"tailnet-shutdown", "tailnet-forget"} <= sent_to_the_sidecar
    assert sent_to_the_sidecar <= wire.OPERATIONS
    assert wire.OPERATIONS <= sent_to_the_sidecar


def test_the_composite_join_budgets_are_not_sidecar_operations() -> None:
    assert not {"join", "join-cli", "join-ipc"} & wire.OPERATIONS
