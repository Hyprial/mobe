"""Check the future serving path without injecting staged operations or budgets."""

from inspect import signature
from unittest.mock import Mock

import pytest

from mobe.core.edge.services.forwarding import controller, policy
from mobe.core.edge.services.forwarding.membership import wire
from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire


@pytest.mark.xfail(strict=False, raises=AssertionError, reason="pending: v8 stdio version")
def test_serving_controller_and_membership_use_v8():
    assert controller.FORWARD_PROTOCOL_VERSION == wire.FORWARD_PROTOCOL_VERSION == 8


@pytest.mark.xfail(strict=False, raises=AssertionError, reason="pending: v8 control-v2 hello")
def test_serving_hello_requires_control_v2():
    capabilities = ["tailnet-membership-v1", "tailnet-control-v2", "unix-inbound-v1"]
    assert controller.CAPABILITIES == set(capabilities)
    client = object.__new__(controller.ForwardingSidecarController)
    client._timeout = 1
    client._up = {"v": 8, "op": "up"}
    hello = {"v": 8, "event": "hello", "sidecar": "test", "capabilities": capabilities}
    client._next = Mock(return_value=hello)
    client._send = Mock(side_effect=StopIteration)
    with pytest.raises(StopIteration):
        client._start()
    client._send.assert_called_once_with(client._up)
    capabilities[1] = "tailnet-control-v1"
    with pytest.raises(policy.ForwardingSidecarError) as caught:
        client._start()
    assert caught.value.code == "SIDECAR_PROTOCOL_MISMATCH"


@pytest.mark.xfail(strict=False, raises=AssertionError, reason="pending: v8 decision paging")
def test_serving_wire_dispatches_invitation_decisions(monkeypatch):
    op = "invite-decisions"
    assert op in wire.OPERATIONS
    assert op in policy.MEMBERSHIP_BUDGETS
    client = fake_wire(monkeypatch, [])
    page = {"decisions": [], "next": ""}
    params = {"tailnetId": "root"}
    client._send = Mock()

    def reply(match, *, deadline):
        request, = client._send.call_args.args
        assert request["op"] == op and request["params"] == params
        assert request["v"] == 8 and request["requestId"]
        assert deadline == 100 + policy.MEMBERSHIP_BUDGETS[op].seconds
        event = {"v": 8, "event": "membership-result", "op": op, "requestId": request["requestId"], "data": page}
        assert match(event)
        return event

    client._await_response = reply
    assert client.membership_request(op, params) == page


@pytest.mark.xfail(strict=False, raises=AssertionError, reason="pending: v8 admission callback removal")
def test_serving_controller_has_no_org_member_admitter_registration():
    cls = controller.ForwardingSidecarController
    assert "org_member_admitter" not in signature(cls).parameters
    assert "org_member_admitter" not in signature(cls.from_environment).parameters
    assert not hasattr(cls, "set_org_member_admitter")
