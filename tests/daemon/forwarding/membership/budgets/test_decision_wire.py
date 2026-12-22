"""Exercise the serving decision wire."""


from types import SimpleNamespace

import pytest

from mobe.core.edge.services.forwarding import controller, policy
from mobe.core.edge.services.forwarding.membership import wire

from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire


DECISIONS = {"invite-decisions", "invite-withdraw"}


def test_serving_membership_v8():
    assert policy.FORWARD_PROTOCOL_VERSION == 8
    assert wire.CAPABILITIES == {"tailnet-membership-v1", "tailnet-control-v2", "unix-inbound-v1"}


def test_decision_wire_and_budgets_agree():
    budgets = policy.MEMBERSHIP_BUDGETS
    assert DECISIONS <= wire.OPERATIONS
    assert wire.OPERATIONS == {op for op, b in budgets.items() if op in b.legs}
    for op in DECISIONS:
        assert budgets[op].seconds == 10
        assert budgets[op].legs == (op,)
    with pytest.raises(TypeError):
        budgets["invite-create"] = None


@pytest.mark.parametrize("op", ["invite-withdraw", "invite-decisions"])
@pytest.mark.parametrize("limit,expected", [(None, 10), (15, 10), (1, 1)])
def test_decision_exchange_uses_existing_correlation_and_deadline(monkeypatch, op, limit, expected):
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
            "v": 8, "op": op, "requestId": request["requestId"], "params": params,
        }
        assert not match({"requestId": "unrelated"})
        event = {"v": 8, "event": "membership-result", "op": op, "requestId": request["requestId"], "data": {}}
        assert match(event)
        return event

    client._next = lambda _waiter, *, deadline: reply(
        lambda candidate: candidate.get("requestId") == sent[-1]["requestId"],
        deadline=deadline,
    )
    assert client.membership_request(op, params, timeout=limit) == {}


@pytest.mark.parametrize("control", ["tailnet-control-v1", "tailnet-control-v2", "allow", None])
def test_decision_hello_requires_control_v2(monkeypatch, control):
    assert wire.CAPABILITIES == {"tailnet-membership-v1", "tailnet-control-v2", "unix-inbound-v1"}
    capabilities = ["tailnet-membership-v1", "unix-inbound-v1"]
    if control:
        capabilities.append(control)
    if control == "allow":
        capabilities.append("tailnet-control-v2")
    hello = {"v": 8, "event": "hello", "sidecar": "test", "capabilities": capabilities}
    sent = []
    waiter = object()
    client = SimpleNamespace(
        _timeout=1,
        _next=lambda *args, **kwargs: hello,
        _up={"v": 8, "op": "up"},
        _unregister_reply=lambda _waiter: None,
    )

    class UpSent(Exception):
        pass

    def send(frame):
        sent.append(frame)
        raise UpSent

    client._send = send
    if control == "tailnet-control-v2":
        with pytest.raises(UpSent):
            controller.ForwardingSidecarController._start(client, waiter)
        assert sent == [client._up]
    else:
        with pytest.raises(policy.ForwardingSidecarError) as caught:
            controller.ForwardingSidecarController._start(client, waiter)
        assert caught.value.code == "SIDECAR_PROTOCOL_MISMATCH"
        assert sent == []
