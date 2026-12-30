"""A signed member action never becomes an operator, HTTP or generic worker method."""

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.runtime.harness import external_protocol
from mobe.kernel import DaemonRequestError


def test_only_the_session_can_reach_the_member_catalog():
    from mobe.core.edge.api.request_catalog.agent.connector.member import COMMUNICATION_REGISTRY

    actions = {"list", "preview", "result", "send", "reply", "ack", "wake", "acceptance"}
    assert set(COMMUNICATION_REGISTRY.names) == {"agent.connector." + action for action in actions}
    for name in COMMUNICATION_REGISTRY.names:
        assert METHOD_REGISTRY.get(name) is None
        spec = COMMUNICATION_REGISTRY.get(name).spec
        assert spec.audience == ("bound-agent",) and not spec.http_exposed
        read = name.rsplit(".", 1)[1] in {"list", "preview", "result"}
        assert spec.mutates is not read
        assert spec.retry == ("safe" if read else "never")
        for origin in (None, "ipc", "member-relay", "connector"):
            with pytest.raises(DaemonRequestError) as denied:
                COMMUNICATION_REGISTRY.invoke(object(), name, {}, trusted_message_origin=origin)
            assert denied.value.code == "CALLER_NOT_AUTHORIZED"


@pytest.mark.parametrize(("action", "input_data", "output"), [
    ("list", {}, {"deliveries": [], "cursor": None}),
    ("preview", {"deliveryId": "d"}, {"deliveryId": "d", "conversationId": "c", "kind": "direct",
                                    "to": "a", "from": "b", "intent": "request", "untrusted": True, "message": "sample"}),
    ("send", {"to": "a", "message": "hello"}, {"status": "accepted", "messageId": "m", "conversationId": "c"}),
    ("reply", {"deliveryId": "d", "message": "hello"}, {"status": "replied", "messageId": "m", "replyMessageId": "r"}),
    ("ack", {"deliveryId": "d"}, {"status": "acknowledged", "messageId": "m"}),
    ("wake", {"deliveryId": "d"}, {"status": "submit", "operation": "op", "prompt": "Check your Mobe inbox."}),
    ("acceptance", {"deliveryId": "d", "status": "accepted", "receipt": "proof"},
     {"status": "accepted", "operation": "op"}),
    ("result", {"operation": "prev"}, {"status": "unknown"}),
])
def test_member_catalog_checks_both_halves_before_releasing_data(action, input_data, output):
    from mobe.core.edge.api import invoke_connector_action

    call = external_protocol.Call.parse(action, "op", input_data)
    calls = []

    def handle(verified):
        calls.append(verified)
        return output

    assert invoke_connector_action(handle, call) == output
    assert calls == [call]
    with pytest.raises(DaemonRequestError):
        invoke_connector_action(lambda _: {**output, "sessionRef": "forbidden"}, call)


def test_public_and_private_actions_cannot_be_smuggled_in():
    from mobe.core.edge.api import invoke_connector_action

    captured = []
    for action, payload in [("release", b"{}"), ("renew", b"{}"), ("list", b'{"from":"other"}'),
                            ("ack", b'{"deliveryId":"d","actor":"another"}')]:
        with pytest.raises((PermissionError, DaemonRequestError)):
            invoke_connector_action(captured.append, external_protocol.Call(action, "op", payload))
    assert not captured
