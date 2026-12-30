"""A published Agent can initiate a sealed private conversation with an organization member.

A named member that runs in a terminal writes such a message as its Agent, and only while it is the
entry member of the cell.  The checks on the recipient and on the Agent's publication stay the same.
"""

import asyncio
import json
from dataclasses import replace
from uuid import NAMESPACE_URL, uuid5

import pytest

from mobe.core.domain.cells.kinds.org.network import member_agents
from mobe.core.domain.messaging.inbox import SubmissionResult
from mobe.core.runtime.ports.interface import LEGACY_USER_DELIVERY_ABSENT, UserDeliveryResult
from mobe.core.edge.api.mcp import StatelessDaemonProxy
from mobe.core.edge.api.mcp.api import DaemonDisconnected
from mobe.kernel import DaemonRequestError, WorkerBinding, bound_request, ipc_errors
from tests.daemon.cells.member_messages.support import Cells
from tests.daemon.channels.mcp.contracts.test_mcp_daemon_alignment import (
    DaemonWireBridgeConnection,
    DaemonWireBridgeFactory,
)
from tests.daemon.conversations.user_target.user_target_support import conversation_entries
from tests.daemon.transport.inbox.test_direct_peer import people as people
from tests.daemon.transport.inbox.test_user_direct import ALICE, BOB
from tests.support.golden.app import SESSIONS, golden_daemon as golden_daemon

pytestmark = pytest.mark.parametrize("people", [True], indirect=True)


@pytest.fixture
def directory(people, monkeypatch):
    rows = []
    for app in people:
        route, = app._test_routes
        route.local["owner"] = app.owner
        app.agent_name = "alpha" if not rows else "beta"
        agent = app.agents.require(app.agent_name)
        rows.append({
            "targetKind": "agent", "targetUri": agent.uri, "agentId": agent.agent_id, "actor": agent.uri,
            "orgs": ["org"], "displayName": "same name", "deliverable": True,
        })
    for app in people:
        app.publications = list(rows)
    monkeypatch.setattr(member_agents, "chat_directory_for_app", lambda app: {"targets": app.publications})
    return rows


def send(app, *, recipient=BOB, key="first", message="agent question", **params):
    actor = app.agents.require(app.agent_name).uri
    return app.handle("message.send", {
        "from": actor, "to": [recipient], "sessionRef": SESSIONS[app.agent_name], "idempotencyKey": key,
        "summary": "question", "message": message, **params,
    }, _trusted_message_origin="ipc")


def retry(app):
    pending, = app._inbox.outbox_items()
    app._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)


@pytest.mark.parametrize("direction", [0, 1])
def test_agent_opens_and_continues_without_push(people, directory, direction):
    first, second = people[direction], people[1 - direction]
    source = first.agents.require(first.agent_name).uri
    recipient = (BOB, ALICE)[direction]
    sent = send(first, recipient=recipient)
    assert sent["ok"] and sent["actingPrincipal"] == source and sent["deliveries"][0]["queued"]
    assert not first._user_delivery.requests
    initial, = first._inbox.outbox_items()
    assert initial.message.direct_user and initial.message.recipient == recipient
    assert initial.message.sender == source
    retry(first)
    assert not first._inbox.outbox_items()
    assert send(first, recipient=recipient)["messageId"] == sent["messageId"]
    follow = send(first, recipient=recipient, key="second", message="continuation", conversationId=sent["conversationId"])
    retry(first)
    expected = [(s["messageId"], source, recipient, t) for s, t in (
        (sent, "agent question"), (follow, "continuation"),
    )]
    for app, reader in ((first, source), (second, recipient)):
        for _ in range(2):
            entries = conversation_entries(app, reader, sent["conversationId"], origin=None)
            assert sorted((row["messageId"], row["from"], row["to"], row["message"]) for row in entries) == sorted(expected)
            app._conversation_recorder.run_once()
    assert not first._user_delivery.requests and not second._user_delivery.requests


@pytest.mark.parametrize("implicit", [False, True])
def test_agent_direct_reuses_a_legacy_submission_receipt(people, directory, monkeypatch, implicit):
    first, _second = people
    recipient = BOB
    operation = "dm1.7500c307-15f5-48ae-8993-4e3ee9df03cc" if implicit else "legacy-operation"
    agent = first.agents.require(first.agent_name).uri
    legacy_id = str(uuid5(NAMESPACE_URL, f"mobe:send:{operation}:{recipient}:0"))
    monkeypatch.setattr(
        first._inbox,
        "submission_result_for_message",
        lambda message_id: SubmissionResult(message_id, accepted=True, queued=False)
        if message_id == legacy_id else None,
    )
    if implicit:
        result = first._response(json.dumps({
            "version": 1, "id": operation, "method": "message.send", "params": {
                "from": agent, "sessionRef": SESSIONS[first.agent_name], "to": [recipient],
                "summary": "question", "message": "agent question",
            },
        }).encode())["result"]
    else:
        result = send(first, recipient=recipient, key=operation)
    assert result["deliveries"] == [{
        "target": recipient, "messageId": legacy_id, "accepted": True, "queued": False,
        "conversationId": result["conversationId"],
    }]
    assert not first._inbox.outbox_items()
    assert not first._user_delivery.requests
    assert result["actingPrincipal"] == agent


def test_agent_direct_reuses_a_legacy_user_delivery_receipt(people, directory, monkeypatch):
    first, _second = people
    recipient = BOB
    operation = "legacy-user-delivery"
    legacy_key = f"{operation}:{recipient}:0"
    legacy_id = str(uuid5(NAMESPACE_URL, f"mobe:send:{legacy_key}"))
    monkeypatch.setattr(
        first._user_delivery,
        "legacy_receipt",
        lambda request: UserDeliveryResult(
            request.message_id, True, native_message_id="platform-old"
        ),
        raising=False,
    )
    result = send(first, recipient=recipient, key=operation)
    assert result["deliveries"][0] == {
        "target": recipient, "messageId": legacy_id, "accepted": True, "queued": False,
        "nativeMessageId": "platform-old", "duplicate": False,
        "conversationId": result["conversationId"],
    }
    assert not first._inbox.outbox_items()


def test_agent_direct_continues_without_legacy_operation_after_explicit_absence(people, directory, monkeypatch):
    first, _second = people
    monkeypatch.setattr(
        first._user_delivery,
        "legacy_receipt",
        lambda request: UserDeliveryResult(
            request.message_id, False, code=LEGACY_USER_DELIVERY_ABSENT,
            definitely_not_sent=True,
        ),
        raising=False,
    )
    result = send(first, recipient=BOB, key="legacy-absent")
    assert result["ok"] and result["deliveries"][0]["queued"]
    assert result["deliveries"][0]["messageId"] != str(
        uuid5(NAMESPACE_URL, f"mobe:send:legacy-absent:{BOB}:0")
    )


def test_fresh_agent_send_does_not_depend_on_legacy_lookup(people, directory, monkeypatch):
    first, second = people
    source = first.agents.require(first.agent_name).uri
    looked_up = []

    def unknown(request):
        looked_up.append(request.message_id)
        return UserDeliveryResult(request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)

    monkeypatch.setattr(first._user_delivery, "legacy_receipt", unknown, raising=False)
    result = first.handle("message.send", {
        "from": source, "sessionRef": SESSIONS[first.agent_name], "to": [BOB],
        "summary": "question", "message": "new question",
    }, _trusted_message_origin="ipc")
    assert result["ok"] and result["deliveries"][0]["queued"]
    assert not looked_up and not first._user_delivery.requests
    expected = str(uuid5(NAMESPACE_URL, f"mobe:dm:{source}:{result['operationId']}:{BOB}:0"))
    assert result["messageId"] == expected
    retry(first)
    assert not first._inbox.outbox_items()
    entry, = conversation_entries(second, BOB, result["conversationId"], origin=None)
    assert (entry["messageId"], entry["from"], entry["to"], entry["message"]) == (
        expected, source, BOB, "new question",
    )


@pytest.mark.parametrize("path", ["ipc", "mcp", "worker", "explicit", "prior", "malformed"])
def test_agent_send_wire_replay_with_unavailable_legacy_owner(people, directory, monkeypatch, path):
    first, second = people
    source = first.agents.require(first.agent_name).uri
    session = SESSIONS[first.agent_name]
    nonce = "7500c307-15f5-48ae-8993-4e3ee9df03cc"
    request_id = {"prior": nonce, "malformed": "dm1.old"}.get(path, "dm1." + nonce)
    params = {"to": [BOB], "summary": "question", "message": "one copy"}
    looked_up = []

    def unknown(request):
        looked_up.append(request.message_id)
        return UserDeliveryResult(request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)

    monkeypatch.setattr(first._user_delivery, "legacy_receipt", unknown, raising=False)
    if path == "mcp":
        calls = []
        dispatch = DaemonWireBridgeConnection.request

        async def drop_first_response(connection, method, params, *, request_id):
            reply = await dispatch(connection, method, params, request_id=request_id)
            calls.append((request_id, reply["messageId"]))
            if len(calls) == 1:
                raise DaemonDisconnected("response lost after local submission")
            return reply

        monkeypatch.setattr(DaemonWireBridgeConnection, "request", drop_first_response)
        result = asyncio.run(StatelessDaemonProxy(DaemonWireBridgeFactory(first)).call(
            actor=source, session_ref=session, method="message.send", params=params, mutation=True,
        ))
        request_id = result["operationId"]
        assert request_id.startswith("dm1.")
        assert calls == [(request_id, result["messageId"])] * 2
    if path == "explicit":
        params["idempotencyKey"] = request_id
    frame = {"version": 1, "id": request_id, "method": "message.send", "params": {
        **params, "actor": source, "sessionRef": session,
    }}

    def invoke():
        if path == "worker":
            method, forwarded = bound_request(frame, WorkerBinding(source, session, first.epoch))
            return first.handle(method, forwarded, _trusted_message_origin="ipc")
        return first._response(json.dumps(frame).encode())["result"]

    if path != "mcp":
        result = invoke()
    if path in ("prior", "explicit", "malformed"):
        assert len(looked_up) == 1 and not result["ok"]
        assert result["deliveries"][0]["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        assert not first._inbox.outbox_items()
        return
    assert result["ok"] and result["deliveries"][0]["queued"]
    assert invoke()["messageId"] == result["messageId"]
    retry(first)
    assert invoke()["messageId"] == result["messageId"]
    assert not looked_up and not first._user_delivery.requests and not first._inbox.outbox_items()
    row, = conversation_entries(second, BOB, result["conversationId"], origin=None)
    assert row["messageId"] == result["messageId"]


@pytest.mark.parametrize("invalid", [None, "", "   ", False, 0, 1, [], {}])
def test_agent_send_refuses_invalid_explicit_key_on_each_ipc_replay(people, directory, monkeypatch, invalid):
    first, _second = people
    frame = json.dumps({
        "version": 1, "id": "previous-request", "method": "message.send", "params": {
            "from": first.agents.require(first.agent_name).uri, "sessionRef": SESSIONS[first.agent_name],
            "to": [BOB], "summary": "question", "message": "no copy", "idempotencyKey": invalid,
        },
    }).encode()
    activity = []
    monkeypatch.setattr(first, "_queue_agent_activity", activity.append)
    responses = [first._response(frame) for _ in range(2)]
    assert [row.get("error", {}).get("code") for row in responses] == [ipc_errors.INVALID_ARGUMENT] * 2
    assert not activity and not first._inbox.outbox_items() and not first._user_delivery.requests


def test_agent_direct_does_not_create_new_delivery_when_legacy_status_is_unknown(people, directory, monkeypatch):
    first, _second = people
    monkeypatch.setattr(
        first._user_delivery,
        "legacy_receipt",
        lambda request: UserDeliveryResult(
            request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
        ),
        raising=False,
    )
    result = send(first, recipient=BOB, key="legacy-unknown")
    assert not result["ok"] and result["deliveries"][0]["queued"] is False
    assert result["deliveries"][0]["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert not first._inbox.outbox_items()


@pytest.mark.parametrize("case", ["no-organization", "unpublished", "other-space", "replaced", "duplicate", "wrong-owner", "reply"])
def test_agent_cannot_bypass_admission_or_fall_back_to_a_platform(people, directory, case):
    first, second = people
    row = directory[0]
    if case == "no-organization":
        first._test_routes = ()
    elif case == "unpublished":
        first.publications.remove(row)
    elif case == "other-space":
        row["orgs"] = ["elsewhere"]
    elif case == "replaced":
        row["agentId"] = "a." + "b" * 26
    elif case == "duplicate":
        first.publications.append(dict(row))
    elif case == "wrong-owner":
        first._test_routes[0].local["owner"] = "unrelated"
    with pytest.raises(DaemonRequestError) as failure:
        send(first, **({"replyTo": "not-an-original"} if case == "reply" else {}))
    assert failure.value.code in (ipc_errors.TARGET_UNRESOLVED, ipc_errors.MESSAGE_REPLY_UNAVAILABLE)
    assert not first._user_delivery.requests and not first._inbox.outbox_items()
    assert not second._inbox.pending_messages(BOB)


@pytest.fixture
def team(people, directory, tmp_path):
    cells = Cells(people[0], tmp_path)
    cells.publish("alpha", "router", "router", "coder")
    return cells, cells.start("alpha", "router"), cells.start("alpha", "coder")


def member_send(cells, member):
    return cells.app.handle("message.send", cells.signed(
        member, to=[BOB], idempotencyKey="member", summary="question", message="agent question",
    ), _trusted_message_origin="ipc")


def refuse_member(cells, people, member):
    with pytest.raises(DaemonRequestError) as failure:
        member_send(cells, member)
    first, second = people
    assert not first._inbox.outbox_items() and not first._user_delivery.requests
    assert not second._inbox.pending_messages(BOB)
    return failure.value.code


def test_the_entry_member_writes_as_its_agent(people, team):
    first, second = people
    cells, router, _coder = team
    agent = cells.agent("alpha")
    sent = member_send(cells, router)
    assert sent["ok"] and sent["actingPrincipal"] == agent
    queued, = first._inbox.outbox_items()
    assert (queued.message.sender, queued.message.recipient) == (agent, BOB)
    retry(first)
    assert [(row.message_id, row.sender) for row in second._inbox.pending_messages(BOB)] == [
        (sent["messageId"], agent)
    ]


def test_a_member_that_is_not_the_entry_cannot_write_as_the_agent(people, team):
    cells, _router, coder = team
    assert refuse_member(cells, people, coder) == ipc_errors.SENDER_NOT_AUTHENTICATED


@pytest.mark.parametrize("during_the_call", [False, True])
def test_a_former_entry_cannot_write_as_the_agent(people, team, monkeypatch, during_the_call):
    from mobe.core.app.application.messaging.direct_users import peer

    cells, router, _coder = team
    find, found = peer.recipient_pin, []

    def change_entry():
        cells.publish("alpha", "coder", "router", "coder")

    def find_and_change(*args, **options):
        found.append(find(*args, **options))
        change_entry()
        return found[-1]

    if during_the_call:
        monkeypatch.setattr(peer, "recipient_pin", find_and_change)
    else:
        change_entry()
    assert refuse_member(cells, people, router) == ipc_errors.SENDER_NOT_AUTHENTICATED
    assert len(found) == int(during_the_call)


@pytest.mark.parametrize("case", ["no-organization", "unpublished", "other-space", "duplicate", "wrong-owner"])
def test_the_entry_member_passes_the_same_checks_as_its_agent(people, directory, team, case):
    cells, router, _coder = team
    first, row = people[0], directory[0]
    if case == "no-organization":
        first._test_routes = ()
    elif case == "unpublished":
        first.publications.remove(row)
    elif case == "other-space":
        row["orgs"] = ["elsewhere"]
    elif case == "duplicate":
        first.publications.append(dict(row))
    else:
        first._test_routes[0].local["owner"] = "unrelated"
    assert refuse_member(cells, people, router) == ipc_errors.TARGET_UNRESOLVED


def test_sender_and_receiver_recheck_the_original_route_and_author(people, directory):
    first, second = people
    send(first)
    pending, = first._inbox.outbox_items()
    msg = pending.message
    for app in (first, second):
        app.publications.remove(directory[0])
        assert not first._direct_messages.deliver(msg)
        app.publications.append(directory[0])
    assert not first._direct_messages.deliver(replace(msg, reply_device=first._test_routes[0].pin))
    assert not first._direct_messages.deliver(replace(msg, sender=directory[1]["actor"]))
    assert not first._direct_messages.deliver(replace(msg, intent="reply"))
    assert not second._inbox.pending_messages(BOB)
    assert first._direct_messages.deliver(msg)
    assert first._direct_messages.deliver(msg)
    assert not first._direct_messages.deliver(replace(msg, payload=b'{"message":"replacement"}'))
    assert len(second._inbox.pending_messages(BOB)) == 1
    for app in people:
        route, = app._test_routes
        app._test_routes = (replace(route, **{
            side: {**row, "addedAt": row["addedAt"] + "-later"}
            for side, row in (("local", route.local), ("peer", route.peer))
        }),)
    retry(first)
    assert first._inbox.outbox_items() and not first._user_delivery.requests


def test_a_queued_agent_message_survives_an_unrelated_roster_change(people, directory):
    first, second = people
    sent = send(first)
    routes, second._test_routes = second._test_routes, ()
    retry(first)
    assert not second._inbox.pending_messages(BOB)
    second._test_routes = routes
    for app in people:
        route, = app._test_routes
        app._test_routes = (replace(route, view={**route.view, "tailnetRevision": 2, "revision": "b" * 64}),)
    retry(first)
    assert [row.message_id for row in second._inbox.pending_messages(BOB)] == [sent["messageId"]]
    assert not first._inbox.outbox_items() and not first._user_delivery.requests


def test_agent_status_only_uses_authenticated_receipts(people, directory, monkeypatch):
    from mobe.core.app.application.messaging.delivery import status_queries
    from mobe.core.domain.messaging.inbox.links.pull import _mesh_records

    first, second = people
    operation = "one-remote-operation-128"
    result = send(first, key=operation)
    mid = result["messageId"]
    actor = directory[0]["actor"]
    identity = {"from": actor, "sessionRef": SESSIONS["alpha"]}
    lookup = first.handle("message.send.key_lookup", {**identity, "operationKey": operation})
    assert lookup["status"] == "accepted" and lookup["messageId"] == mid
    monkeypatch.setattr(status_queries, "query_delivery_status", lambda *a, **kw: pytest.fail("unsigned status"))
    def state():
        return first.handle("message.status", {**identity, "messageId": mid})["state"]
    assert state() == "pending"
    first._inbox.retire_outbox_receipt(actor, mid)
    assert state() == "pending"
    retry(first)
    assert state() == "fetched"
    for app in people:
        record, = app._inbox.delivery_status_records(actor, message_id=mid)
        assert not _mesh_records([record], actor, mid)
    with pytest.raises(DaemonRequestError) as failure:
        send(first, key=operation, message="rewritten")
    assert failure.value.code == ipc_errors.INVALID_ARGUMENT
    assert len(second._inbox.pending_messages(BOB)) == 1


@pytest.mark.parametrize("case", ["prefix", "unmarked", "author", "messageId", "intent", "replyTo", "metadata",
                                  "expired", "origin", "payload", "oversize", "conversation"])
def test_opened_agent_requests_must_match_their_sealed_binding(people, directory, case):
    import base64
    import hashlib
    import json

    from mobe.core.app.application.messaging.direct_users import peer
    from mobe.core.domain.messaging.interface import encode_delivery_frame

    first, second = people
    send(first)
    item, = first._inbox.outbox_items()
    message = replace(item.message, origin_node=first.node_id)
    route, = first._test_routes
    raw = peer.body_bytes(message)
    binding = peer._binding(first, message, route, hashlib.sha256(raw).hexdigest(), incoming=False)
    if case in ("replyTo", "metadata"):
        body = json.loads(message.payload)
        if case == "replyTo":
            body["replyTo"] = "forged"
        else:
            body["origin"]["onBehalfOf"] = ALICE
        message = replace(message, payload=json.dumps(body).encode())
    if case in ("expired", "origin", "author", "intent", "messageId", "conversation", "oversize"):
        message = replace(message, **{
            "expired": {"created_at_ms": 1}, "origin": {"origin_node": second.node_id},
            "author": {"sender": ALICE}, "intent": {"intent": "reply"}, "messageId": {"message_id": "replacement"},
            "conversation": {"conversation_id": "g." + "b" * 26}, "oversize": {"conversation_id": "c" * 1025},
        }[case])
        binding.update(messageId=message.message_id, conversationId=message.conversation_id)
    body = ({"prefix": b"mobe-agent-dm/v0\n", "unmarked": b""}.get(case, b"mobe-agent-dm/v1\n")
            + encode_delivery_frame(message))
    if case != "payload":
        binding["digest"] = hashlib.sha256(body).hexdigest()
    else:
        body += b" "
    sealed = first._direct_messages._seal(route, "body", binding, body)
    assert not list(second._direct_messages._answer("", sealed))
    assert not second._inbox.pending_messages(BOB)
    assert base64.urlsafe_b64encode(message.payload) not in sealed
