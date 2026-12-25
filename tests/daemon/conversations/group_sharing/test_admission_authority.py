"""Sealed application, review, session-only consumption and recovery."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote import authority
from mobe.core.domain.messaging.conversations.groups import GroupLog, fold_group
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.group_sharing.test_group_peer import _pair
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, _setup
from tests.support.golden.app import golden_daemon as golden_daemon

METHOD = "conversations.admission"
KEY = "a" * 32


@pytest.fixture
def service(golden_daemon, monkeypatch):
    boot, root = _setup(golden_daemon, monkeypatch)
    first, second, route, bus = _pair(boot, monkeypatch)
    for index, row in enumerate([route.local, route.peer]):
        row.update(uid="u.ou_" + str(index) * 32)
    monkeypatch.setattr(boot.app, "_direct_messages", first.channel.direct, raising=False)
    first.channel.direct.groups = first
    delivered = []

    def receive(message):
        delivered.append(message)
        boot.app._inbox.receive(message)
        boot.app._inbox.fetch_pending(message.recipient)
        return True

    monkeypatch.setattr(boot.app, "_local_delivery", SimpleNamespace(deliver=receive), raising=False)
    params = dict(conversationId=root, title="release", recipient=boot.address("alpha"),
                  request=KEY, confirm=True, org=route.org)

    def apply(**change):
        return authority._apply(second.app, second, {**params, **change})

    def review(action="list", **change):
        return boot.call(METHOD, **{**dict(conversationId=root, action=action, request=KEY), **change})["items"]

    def execute(agent="alpha"):
        return boot.call(ADD, agent, conversationId=root, member="application:" + KEY, idempotencyKey="try")

    return SimpleNamespace(**locals())


def test_confirmed_request_and_single_session_execution(service):
    s = service
    assert s.apply()["ok"]
    assert s.review()[0]["state"] == "pending"
    assert not s.delivered
    assert s.review("approve")[0]["state"] == "approved"
    msg, = s.delivered
    assert msg.recipient == s.params["recipient"] and KEY.encode() in msg.payload
    assert s.execute()["members"][-1]["memberId"] == "user:guest"
    assert s.review()[0]["state"] == "consumed"
    with pytest.raises(DaemonRequestError):
        s.execute()


@pytest.mark.parametrize("case", ["revoke", "elapsed", "seat", "wrong-agent", "operator", "pending"])
def test_no_effect_without_exact_live_grant(service, case, monkeypatch):
    s = service
    s.apply()
    actor = "alpha"
    if case != "pending":
        grant, = s.review("approve")
        if case == "revoke":
            s.review("revoke")
        if case == "elapsed":
            monkeypatch.setattr(authority, "_now", lambda: grant["expiresAt"])
        if case == "seat":
            s.route.local.update(addedAt="changed")
        if case == "wrong-agent":
            actor = "beta"
        if case == "operator":
            actor = s.first.local().read_status(s.root).state.created_by
    with pytest.raises(DaemonRequestError):
        s.execute(actor)
    assert not s.first.local().read_status(s.root).state.member("user:guest")


def test_requires_explicit_consent_and_correct_authority(service):
    s = service
    for field in [dict(confirm=False), dict(org="other"), dict(title="release-confusable")]:
        with pytest.raises((PermissionError, DaemonRequestError)):
            s.apply(**field)
    assert s.review() == []
    s.apply()
    with pytest.raises(DaemonRequestError):
        s.review("approve", who="alpha")
    assert not s.delivered


def test_parallel_consumers_append_once(service):
    service.apply()
    service.review("approve")

    def attempt(_):
        try:
            return service.execute()["entryId"]
        except DaemonRequestError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert len(list(filter(bool, pool.map(attempt, range(2))))) == 1
    assert service.review()[0]["state"] == "consumed"


def test_crash_between_group_commit_and_consumption_reconciles(service, monkeypatch):
    s = service
    s.apply()
    s.review("approve")
    write = authority.requests._write_read

    def interrupted(*args, **kwargs):
        write(*args, **kwargs)
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(authority.requests, "_write_read", interrupted)
        with pytest.raises(InterruptedError):
            s.execute()
    entries = s.first.local().read_status(s.root).entries
    assert s.review()[0]["state"] == "consumed"
    with pytest.raises(DaemonRequestError):
        s.execute()
    assert s.first.local().read_status(s.root).entries == entries


def test_a_saved_admission_with_late_content_is_never_an_invitation_to_retry(service, monkeypatch):
    s = service
    s.apply()
    s.review("approve")
    append, read_status, steps = GroupLog.append, GroupLog.read_status, []

    def saved(*args, **kwargs):
        result = append(*args, **kwargs)
        steps.append("saved")
        return result

    def late(*args):
        read = read_status(*args)
        if steps != ["saved"]:
            return read
        steps.append("late")
        return replace(read, entries=(), pending=True, state=fold_group(()))

    with monkeypatch.context() as patch:
        patch.setattr(GroupLog, "append", saved)
        patch.setattr(GroupLog, "read_status", late)
        with pytest.raises(DaemonRequestError) as caught:
            s.execute()
    assert steps == ["saved", "late"]
    assert (caught.value.code, caught.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "saved"})
    assert s.first.local().read_status(s.root).state.member("user:guest")
    assert s.review()[0]["state"] == "consumed"


def test_restart_after_approval_requires_original_actor(service, monkeypatch):
    s = service
    s.apply()
    s.review("approve")
    replacement, _, route, _ = _pair(s.boot, monkeypatch)
    route.local.update(s.route.local)
    route.peer.update(s.route.peer)
    s.first.channel.direct.groups = replacement
    with pytest.raises(DaemonRequestError):
        s.execute("beta")
    assert s.execute()["members"][-1]["memberId"] == "user:guest"
    assert s.review()[0]["state"] == "consumed"


@pytest.mark.parametrize("failure", ["channel", "application", "delivery"])
def test_unconfirmed_admission_uses_registered_transient_error(service, monkeypatch, failure):
    if failure == "channel":
        monkeypatch.setattr(service.boot.app, "_direct_messages", None)
        invoke = service.review
    elif failure == "application":
        monkeypatch.setattr(service.second.channel, "send", lambda *args: False)
        invoke = service.apply
    else:
        service.apply()
        monkeypatch.setattr(service.boot.app._local_delivery, "deliver", lambda message: False)

        def invoke():
            return service.review("approve")

    with pytest.raises(ipc_errors.DaemonUnavailableError) as caught:
        invoke()
    assert caught.value.code == ipc_errors.DAEMON_UNAVAILABLE
    assert not service.first.local().read_status(service.root).state.member("user:guest")


@pytest.mark.parametrize("case", ["unread", "settled", "forged", "wrong-root"])
def test_admission_requires_the_outstanding_original(service, case):
    from dataclasses import replace

    s = service
    s.apply()
    s.boot.app._local_delivery.deliver = lambda msg: s.delivered.append(msg) or True
    s.review("approve")
    inbox = s.boot.app._inbox
    msg, = s.delivered
    if case == "forged":
        msg = replace(msg, payload=b'{"message":"another request"}')
    inbox.receive(msg)
    if case != "unread":
        inbox.fetch_pending(msg.recipient)
    if case == "settled":
        inbox.ack(msg.recipient, KEY)
    root = s.boot.create(["alpha"], title="other", key="other")["conversationId"] if case == "wrong-root" else s.root
    with pytest.raises(DaemonRequestError):
        s.boot.call(ADD, "alpha", conversationId=root, member="application:" + KEY, idempotencyKey=KEY)
    assert s.review()[0]["state"] == "approved"


@pytest.mark.anyio
async def test_managed_tool_consumes_only_this_fetched_application(service):
    from mcp.client._memory import InMemoryTransport
    from mcp.client.session import ClientSession

    from mobe.core.edge.api.mcp import StatelessDaemonProxy, create_mcp_server
    from tests.daemon.channels.mcp.contracts.test_mcp_delegate_removed import RecordingBridge, RecordingBridgeFactory

    s = service
    s.apply()
    s.review("approve")
    msg, = s.delivered
    assert b"harness_admit_member" in msg.payload
    assert b"mobe message" not in msg.payload
    bridge = RecordingBridge(s.boot.app)
    server = create_mcp_server(
        StatelessDaemonProxy(RecordingBridgeFactory(bridge)), actor=msg.recipient,
        session_ref=s.boot.caller("alpha")["sessionRef"], workflow_tools=True,
    )
    async with (
        InMemoryTransport(server) as (reader, writer),
        ClientSession(reader, writer) as client,
    ):
        await client.initialize()
        tool = "harness_admit_member"
        schema = next(t.input_schema for t in (await client.list_tools()).tools if t.name == tool)
        assert set(schema["properties"]) == {"messageId", "conversationId"}
        params = {"messageId": KEY, "conversationId": s.root}
        assert (await client.call_tool(tool, {**params, "messageId": "user:guest"})).is_error
        assert not bridge.calls
        assert (await client.call_tool(tool, {**params, "messageId": "b" * 32})).is_error
        assert len(bridge.calls) == 1 and bridge.calls[0][0] == ADD and bridge.calls[0][1]
        bridge.calls.clear()
        assert s.review()[0]["state"] == "approved"
        result = await client.call_tool(tool, params)
        assert not result.is_error, (result.content, bridge.calls)
        assert bridge.calls == [(ADD, None)]
        assert s.review()[0]["state"] == "consumed"
        assert (await client.call_tool(tool, params)).is_error


@pytest.mark.parametrize("action", ["application", "snapshot", "withdraw", "post"])
def test_a_cut_group_query_is_unconfirmed_and_a_post_is_unknown(action):
    from unittest.mock import Mock

    from mobe.core.app.application.messaging.inbox_surface.groups.remote.channel import GroupChannel
    from mobe.core.domain.messaging.interface import RecordOutcomeUnknown

    session = Mock()
    session.query.side_effect = TimeoutError("transport session was replaced")
    direct = SimpleNamespace(
        app=SimpleNamespace(node_id="node-a"), session=session,
        keys=SimpleNamespace(prefix="mobe/v1", encode_identity=lambda value: value),
        _seal=lambda *_args: b"sealed",
    )
    route = SimpleNamespace(local={"uid": "one", "deviceId": "node-a"}, peer={"uid": "two", "deviceId": "node-b"})
    channel = GroupChannel(direct, lambda *_args: True)
    if action == "post":
        with pytest.raises(RecordOutcomeUnknown):
            channel.send(route, "group", action, {}, unknown_on_missing=True)
    else:
        assert channel.send(route, "group", action, {}) is False
    session.query.assert_called_once()
