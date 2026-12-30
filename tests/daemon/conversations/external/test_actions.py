"""Only daemon-bound workers send. Unknown outcomes are read back without retrying."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest

from mobe.core.runtime.harness.external import Binding, Call, HostRoute
from mobe.kernel import DaemonRequestError, WorkerBinding
from tests.daemon.conversations.group_delivery.delivery_support import (
    group_daemon, make_group, messages, row_ids, send,
)
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.support.golden.app import SESSIONS, golden_daemon as golden_daemon
from .test_recipient import direct, state


@pytest.fixture
def scene(golden_daemon, monkeypatch):
    return group_daemon(golden_daemon, monkeypatch)


def service(scene, name="alpha", **changes):
    from mobe.core.app.application.messaging.inbox_surface.external import MemberCalls

    agent = scene.app.agents.require(name)
    route = HostRoute("install", "bot-" + name, "root", "authorization-1")
    pinned = Binding(scene.app.owner, scene.app.node_id, agent.uri, str(agent.entity_token),
                     "main", "1", route, b"a" * 32)
    principal = WorkerBinding(agent.uri, SESSIONS[name], scene.app.epoch)
    return MemberCalls(scene.app, replace(pinned, **changes), str(uuid4()), principal, require_live=lambda: None)


def call(calls, action, operation="op1", **params):
    return calls(Call.parse(action, operation, params))


def result(calls, operation="op1"):
    return calls(Call.parse("result", "check", {"operation": operation}))


def test_single_recipient_send_same_number_and_different_payload(scene):
    calls = service(scene)
    target = scene.address("beta")
    params = {"to": target, "message": "hello world"}
    assert result(calls) == {"status": "unknown"}
    original = call(calls, "send", **params)
    assert original["status"] == "accepted"
    assert call(service(scene), "send", **params) == result(calls) == original
    assert result(service(scene, "gamma")) == {"status": "unknown"}
    for changed in ({"message": "other"}, {"to": scene.address("gamma")}, {"summary": "different"}):
        with pytest.raises(PermissionError):
            call(calls, "send", **{**params, **changed})
    assert not call(service(scene, "gamma"), "list")["deliveries"]
    received, = call(service(scene, "beta"), "list")["deliveries"]
    assert received["deliveryId"] == original["messageId"]
    body = call(service(scene, "beta"), "preview", deliveryId=received["deliveryId"])
    assert body["from"] == scene.address("alpha")
    assert body["message"] == params["message"]


def test_uid_send_does_not_claim_an_external_notification_as_delivery(scene, monkeypatch):
    pin_owner(scene.app, monkeypatch)
    calls = service(scene)
    sent = call(calls, "send", to=BOUND_TARGET, message="for a person")
    assert sent["status"] == "accepted"
    row, = scene.app._inbox.pending_messages(BOUND_TARGET)
    assert row.message_id == sent["messageId"]
    assert row.sender == scene.address("alpha") and row.recipient == BOUND_TARGET
    assert result(calls) == sent
    assert "pushed" not in sent and "sessionRef" not in str(sent)


def test_agent_reply_and_group_reply_use_original_id(scene):
    calls = service(scene)
    d = direct(scene)
    response = call(calls, "reply", deliveryId=d, message="my reply")
    assert response["status"] == "replied"
    assert response == call(service(scene), "reply", deliveryId=d, message="my reply")
    row, = scene.app._inbox.pending_messages(scene.address("gamma"))
    assert row.sender == scene.address("alpha")
    assert row.message_id == response["replyMessageId"]
    group = make_group(scene)
    original = send(scene, group, "ping", key="mention", mentions=[scene.agent_id("alpha")])
    d2, = row_ids(scene, "alpha")
    answer = call(calls, "reply", "answer2", deliveryId=d2, message="my answer")
    assert result(calls, "answer2") == answer
    assert not row_ids(scene, "alpha")
    _, posted = messages(scene, group)
    assert posted["from"] == scene.agent_id("alpha")
    assert posted["replyTo"]["messageId"] == original["messageId"]
    assert posted["messageId"] == answer["replyMessageId"]


def test_ack_does_not_reopen_and_wrong_recipient_cannot_settle(scene):
    d = direct(scene)
    before = state(scene, d)
    for action, extra in (("ack", {}), ("reply", {"message": "no"}), ("wake", {})):
        with pytest.raises(PermissionError):
            call(service(scene, "beta"), action, deliveryId=d, **extra)
    assert state(scene, d) == before
    assert call(service(scene), "ack", deliveryId=d)["status"] == "acknowledged"
    assert not call(service(scene), "list")["deliveries"]
    assert result(service(scene))["status"] == "acknowledged"


@pytest.mark.parametrize("answer_lost", [True, False])
def test_uncertain_send_never_retries_and_only_queries_the_saved_business_key(scene, monkeypatch, answer_lost):
    original = scene.app.dispatch_worker_relay
    writes = []

    def lost(envelope):
        writes.append(envelope)
        if answer_lost:
            original(envelope)
        raise TimeoutError("no reply")

    monkeypatch.setattr(scene.app, "dispatch_worker_relay", lost)
    params = {"to": scene.address("beta"), "message": "sensitive test string"}
    assert call(service(scene), "send", **params)["status"] == "unknown"
    lookup = result(service(scene))
    assert lookup["status"] == ("accepted" if answer_lost else "unknown")
    assert call(service(scene), "send", **params) == lookup
    assert len(writes) == 1
    assert len(scene.app._inbox.pending_messages(scene.address("beta"))) == int(answer_lost)
    for path in scene.app.state_dir.glob("external-operations.sqlite3*"):
        contents = path.read_bytes()
        for value in (params["message"], SESSIONS["alpha"], "authorization-1"):
            assert value.encode() not in contents


def test_binding_change_hides_prior_receipts_and_cannot_fork_an_operation(scene):
    send_args = dict(to=scene.address("beta"), message="once")
    assert call(service(scene), "send", **send_args)["status"] == "accepted"
    new = service(scene, version="2")
    assert result(new) == {"status": "unknown"}
    with pytest.raises(PermissionError):
        call(new, "send", **send_args)
    assert len(scene.app._inbox.pending_messages(scene.address("beta"))) == 1


def test_concurrent_same_operation_submits_once(scene, monkeypatch):
    writes = []
    original = scene.app.dispatch_worker_relay

    def counted(envelope):
        writes.append(envelope)
        return original(envelope)

    monkeypatch.setattr(scene.app, "dispatch_worker_relay", counted)
    calls = service(scene)
    target = scene.address("beta")
    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(pool.map(lambda _: call(calls, "send", to=target, message="once"), range(4)))
    assert len(writes) == 1 and result(calls)["status"] == "accepted"
    assert {a["status"] for a in answers} <= {"accepted", "unknown"}


@pytest.mark.parametrize("name", ["owner", "device", "agent", "entity"])
def test_current_member_only(scene, name):
    with pytest.raises((PermissionError, DaemonRequestError)):
        call(service(scene, **{name: "other"}), "list")


@pytest.mark.parametrize("to", ["alpha", "user:op", "@my-org", "adapter:lark:an-id", "g.somegroup"])
def test_no_display_names_user_aliases_adapters_or_arbitrary_targets(scene, to):
    with pytest.raises(PermissionError):
        call(service(scene), "send", to=to, message="test")


def test_time_spent_on_durable_reservation_must_not_extend_a_lease(scene, monkeypatch):
    calls = service(scene)
    before = calls.ops.begin
    valid = True

    def refuse_expired():
        if not valid:
            raise PermissionError("expired")

    def delayed(*args):
        nonlocal valid
        won = before(*args)
        valid = False
        return won

    calls.require_live = refuse_expired
    monkeypatch.setattr(calls.ops, "begin", delayed)
    with pytest.raises(PermissionError, match="expired"):
        call(calls, "send", to=scene.address("beta"), message="too late")
    assert not scene.app._inbox.pending_messages(scene.address("beta"))
    assert result(service(scene)) == {"status": "unknown"}
