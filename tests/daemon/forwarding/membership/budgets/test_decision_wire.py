"""Exercise the next membership wire through injected tables, keeping decision paging staged."""

from types import SimpleNamespace

import pytest

from mobe.core.edge.services.forwarding import controller, policy
from mobe.core.edge.services.forwarding.membership import wire
from mobe.kernel.impl.contracts.channels import forwarding

from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire


DECISIONS = {"invite-decisions", "invite-withdraw"}


def test_serving_membership_stays_on_v7():
    assert policy.FORWARD_PROTOCOL_VERSION == 7
    assert wire.CAPABILITIES == {"tailnet-membership-v1", "tailnet-control-v1", "unix-inbound-v1"}
    assert DECISIONS.intersection(policy.MEMBERSHIP_BUDGETS) == {"invite-withdraw"}
    assert DECISIONS.intersection(wire.OPERATIONS) == {"invite-withdraw"}
    client = object.__new__(controller.ForwardingSidecarController)
    with pytest.raises(policy.ForwardingSidecarError) as caught:
        client.membership_request("invite-decisions", {})
    assert caught.value.code == "BAD_REQUEST"


def test_decision_wire_and_budgets_agree():
    budgets = forwarding.DECISION_MEMBERSHIP_BUDGETS
    assert budgets.keys() - policy.MEMBERSHIP_BUDGETS.keys() == {"invite-decisions"}
    for op, budget in policy.MEMBERSHIP_BUDGETS.items():
        assert budgets[op] == budget
    assert wire.DECISION_OPERATIONS == wire.OPERATIONS | DECISIONS
    assert wire.DECISION_OPERATIONS == {op for op, b in budgets.items() if op in b.legs}
    for op in DECISIONS:
        assert budgets[op].seconds == 10
        assert budgets[op].legs == (op,)
    with pytest.raises(TypeError):
        budgets["invite-create"] = None


@pytest.mark.parametrize("version,op", [(7, "invite-withdraw"), (8, "invite-withdraw"), (8, "invite-decisions")])
@pytest.mark.parametrize("limit,expected", [(None, 10), (15, 10), (1, 1)])
def test_decision_exchange_uses_existing_correlation_and_deadline(monkeypatch, version, op, limit, expected):
    if version == 8:
        monkeypatch.setattr(wire, "FORWARD_PROTOCOL_VERSION", 8)
        monkeypatch.setattr(wire, "OPERATIONS", wire.DECISION_OPERATIONS)
        monkeypatch.setattr(policy, "MEMBERSHIP_BUDGETS", forwarding.DECISION_MEMBERSHIP_BUDGETS)
    client = fake_wire(monkeypatch, [])
    sent = []
    client._send = sent.append
    params = {"tailnetId": "root"}
    if op == "invite-withdraw":
        params.update(operationId="w", inviteId="i", generation="g")

    def reply(match, *, deadline):
        assert deadline == 100 + expected
        request, = sent
        assert request["requestId"] and request == {
            "v": version, "op": op, "requestId": request["requestId"], "params": params,
        }
        assert not match({"requestId": "unrelated"})
        event = {"v": version, "event": "membership-result", "op": op, "requestId": request["requestId"], "data": {}}
        assert match(event)
        return event

    client._await_response = reply
    assert client.membership_request(op, params, timeout=limit) == {}


@pytest.mark.parametrize("control", ["tailnet-control-v1", "tailnet-control-v2", "allow", None])
def test_decision_hello_requires_control_v2(monkeypatch, control):
    assert wire.DECISION_CAPABILITIES == {"tailnet-membership-v1", "tailnet-control-v2", "unix-inbound-v1"}
    monkeypatch.setattr(controller, "FORWARD_PROTOCOL_VERSION", 8)
    monkeypatch.setattr(controller, "CAPABILITIES", wire.DECISION_CAPABILITIES)
    capabilities = ["tailnet-membership-v1", "unix-inbound-v1"]
    if control:
        capabilities.append(control)
    if control == "allow":
        capabilities.append("tailnet-control-v2")
    hello = {"v": 8, "event": "hello", "sidecar": "test", "capabilities": capabilities}
    sent = []
    client = SimpleNamespace(_timeout=1, _next=lambda **kwargs: hello, _up={"v": 8, "op": "up"})

    class UpSent(Exception):
        pass

    def send(frame):
        sent.append(frame)
        raise UpSent

    client._send = send
    if control == "tailnet-control-v2":
        with pytest.raises(UpSent):
            controller.ForwardingSidecarController._start(client)
        assert sent == [client._up]
    else:
        with pytest.raises(policy.ForwardingSidecarError) as caught:
            controller.ForwardingSidecarController._start(client)
        assert caught.value.code == "SIDECAR_PROTOCOL_MISMATCH"
        assert sent == []
