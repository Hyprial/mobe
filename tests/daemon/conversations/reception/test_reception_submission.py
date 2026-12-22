"""The confirmation, application, approval and member entry each have their own evidence."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote import authority
from mobe.core.app.application.messaging.inbox_surface.groups.remote.reception.application import sender
from mobe.core.domain.messaging.interface import RecordOutcomeUnknown
from mobe.kernel import DaemonRequestError
from tests.daemon.conversations.group_sharing.test_admission_authority import service as service
from tests.daemon.conversations.group_sharing.test_remote_members import ADD
from tests.daemon.conversations.reception.test_reception_applicant import applicant as applicant
from tests.daemon.conversations.reception.test_reception_dialog import dialog as dialog
from tests.daemon.conversations.reception.test_reception_scope import reception as reception
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def submission(applicant, monkeypatch):
    a = applicant
    d, s = a.d, a.d.s
    agent = d.agent
    entry = [agent]
    monkeypatch.setattr(d.r.scope, "live_entry", lambda app, addr: (
        (entry[0], d.r.live[addr]) if addr in d.r.live else None
    ))
    offer = a.say("请拉我进release")
    token = a.displayed(offer)
    op = uuid4().hex
    events = []
    receive = s.first.channel.receive

    def accept(route, root, action, data):
        events.append((route, root, action, data))
        return receive(route, root, action, data)

    monkeypatch.setattr(s.first.channel, "receive", accept)

    def submit(text="确认加入", *, operation=op, receipt=token):
        return a.connection().confirm(text, operation, receipt)

    def status():
        return a.connection().result(offer["replyId"])

    def grant():
        item, = s.review()
        s.boot.advance()
        s.review("approve", request=item["request"])
        return item["request"]

    def execute(key, actor="alpha"):
        return s.boot.call(ADD, actor, conversationId=s.root,
                           member="application:" + key, idempotencyKey=key)

    return SimpleNamespace(**locals())


def test_no_application_before_confirmation_no_member_before_execution(submission):
    p = submission
    assert not p.s.review() and not p.s.delivered
    result = p.submit()
    assert result["phase"] == "pending"
    assert p.status()["phase"] == "pending"
    assert p.submit() == result
    assert len(p.events) == 1
    assert not p.s.delivered
    assert len(p.d.rows()) == 3
    item, = p.s.review()
    assert item["state"] == "pending" and item["applicant"] == "user:guest"
    key = item["request"]
    assert key != p.op and key not in str(result)
    assert key not in {entry.message_id for entry in p.d.rows()}
    assert not p.d.r.log.read_status(p.s.root).state.member("user:guest")
    with pytest.raises(DaemonRequestError):
        p.execute(key)
    assert p.grant() == key
    assert p.status()["phase"] == "approved"
    message, = p.s.delivered
    assert message.message_id == key and message.conversation_id != p.offer["conversationId"]
    assert p.s.root.encode() in message.payload
    with pytest.raises(DaemonRequestError):
        p.execute(key, "beta")
    assert p.execute(key)["members"][-1]["memberId"] == "user:guest"
    assert p.status()["phase"] == "consumed"
    with pytest.raises(DaemonRequestError):
        p.execute(key)
    assert len(p.s.delivered) == 1
    route, cid, action, data = p.events[0]
    assert p.receive(route, cid, action, data)
    assert not p.receive(route, cid, action, {**data, "ack": uuid4().hex})
    assert len(p.s.review()) == len(p.s.delivered) == 1


@pytest.mark.parametrize("case", [
    "other", "text", "time", "old-login", "stopped", "session", "changed", "seat", "receipt",
    "cancel", "stale", "revoke", "interruption", "another-target", "not-confirmed",
])
def test_unrelated_or_invalid_confirmation_never_submits(submission, case):
    p = submission
    r = p.d.r
    kw = {}
    if case == "other":
        kw["text"] = "确认加入release"
    if case == "text":
        kw["text"] = "有人说确认"
    if case == "not-confirmed":
        kw["text"] = " 确认 "
    if case == "time":
        p.s.boot.advance(301_000)
    if case == "old-login":
        p.a.session[1] += 1
    if case == "stopped":
        r.live.clear()
    if case == "session":
        r.live[p.agent] = "later"
    if case == "changed":
        r.configure(r.scope.current(r.log.read_status(p.s.root))[0])
    if case == "seat":
        p.d.route.local["addedAt"] = "other"
    if case == "receipt":
        kw["receipt"] = uuid4().hex
    if case == "cancel":
        assert p.a.say("取消", ref=p.token)["phase"] == "canceled"
    if case == "stale":
        p.a.connection().forget(p.offer["replyId"])
    if case == "revoke":
        r.configure(r.scope.current(r.log.read_status(p.s.root))[0], None, None)
    if case == "interruption":
        p.a.say("我想进群")
    if case == "another-target":
        p.a.say("请拉我进another")
    with pytest.raises((PermissionError, RecordOutcomeUnknown)):
        p.submit(**kw)
    assert not p.s.review() and not p.events and not p.s.delivered


@pytest.mark.parametrize("where", ["confirmation", "application"])
def test_dropped_answer_requires_lookup_not_retry(submission, where, monkeypatch):
    p = submission
    query = p.s.bus.query
    calls = []

    def drop(key, frame, **kwargs):
        result = query(key, frame, **kwargs)
        calls.append(key)
        if where == "confirmation" and len(p.d.rows()) == 3 and not p.events:
            return []
        if where == "application" and "/group/" in key:
            return []
        return result

    with monkeypatch.context() as patch:
        patch.setattr(p.s.bus, "query", drop)
        result = p.submit()
    assert result["phase"] == "unknown"
    assert p.submit() == result
    with monkeypatch.context() as patch:
        patch.setattr(p.a.client.Connection, "probe", lambda *_: pytest.fail("started a second turn"))
        with pytest.raises(RecordOutcomeUnknown):
            p.a.say("请拉我进release")
    assert p.status()["phase"] == ("unknown" if where == "confirmation" else "pending")
    with pytest.raises(PermissionError):
        p.submit(operation=uuid4().hex)
    assert len(p.events) == len(p.s.review()) == int(where == "application")
    assert not p.s.delivered
    if where == "confirmation":
        with pytest.raises(RecordOutcomeUnknown):
            p.a.say("我想进群")
    else:
        p.grant()
        p.s.boot.advance(61_000)
        assert p.status()["phase"] == "expired"
        assert p.a.say("我想进群")["phase"] == "prompt"
        assert p.submit() == result


def test_another_tab_cannot_replace_a_confirmation_during_the_probe(submission, monkeypatch):
    p = submission
    other = p.a.connection()
    probe = other.probe

    def race(profile):
        version = probe(profile)
        with monkeypatch.context() as patch:
            patch.setattr(sender, "_send", lambda *args: "unknown")
            assert p.submit()["phase"] == "unknown"
        return version

    monkeypatch.setattr(other, "probe", race)
    with pytest.raises(RecordOutcomeUnknown):
        other.talk("我想进群", uuid4().hex, None)
    assert not p.events and not p.s.review()


def test_lookup_can_finish_before_an_inflight_confirmation_returns(submission, monkeypatch):
    p = submission
    send = sender._send

    def submit_then_read(*args):
        with pytest.raises(RecordOutcomeUnknown):
            p.a.say("我想进群")
        assert send(*args) == "pending"
        assert p.status() == {"phase": "pending"}
        return "unknown"

    monkeypatch.setattr(sender, "_send", submit_then_read)
    original = p.submit()
    assert original["phase"] == "unknown"
    assert p.submit() == original
    assert p.status() == {"phase": "pending"}
    assert len(p.events) == len(p.s.review()) == 1
    key = p.grant()
    p.s.review("revoke", request=key)
    assert p.status() == {"phase": "revoked"}
    assert p.a.say("我想进群")["phase"] == "prompt"


def test_identical_delivery_replays_are_read_only_and_foreign_binding_is_rejected(submission):
    p = submission
    assert p.submit("确认")["phase"] == "pending"
    assert len(p.events) == 1
    route, root, action, data = p.events[0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(pool.map(lambda _: p.receive(route, root, action, data), range(2)))
    assert not p.receive(route, root, action, {**data, "ref": uuid4().hex})
    assert not p.receive(route, root, action, {**data, "agent": p.s.boot.address("beta")})
    assert not p.receive(route, "g." + "x" * 26, action, data)
    assert len(p.s.review()) == 1 and not p.s.delivered


@pytest.mark.parametrize("when", ["review", "execute"])
@pytest.mark.parametrize("case", ["version", "session", "unpublished", "revoked", "seat", "stale", "org-name"])
def test_authority_rechecks_the_named_session_and_opt_in(submission, when, case):
    p = submission
    assert p.submit()["phase"] == "pending"
    key = p.s.review()[0]["request"]
    if when == "execute":
        p.grant()
    r = p.d.r
    if case == "version":
        r.configure(r.scope.current(r.log.read_status(p.s.root))[0])
    if case == "session":
        r.live[p.agent] = "new-session"
    if case == "org-name":
        p.s.boot.fs.update_space_meta(p.d.route.view["spaceId"], {"orgName": "另一组织名"})
    if case == "unpublished":
        r.targets.clear()
    if case == "revoked":
        r.configure(r.scope.current(r.log.read_status(p.s.root))[0], None, None)
    if case == "seat":
        p.d.route.local["addedAt"] = "new"
    if case == "stale":
        r.directory["orgDirectoryStatus"][p.d.route.org] = "partial"
    with pytest.raises(DaemonRequestError):
        p.grant() if when == "review" else p.execute(key)
    assert not r.log.read_status(p.s.root).state.member("user:guest")
    assert len(p.s.delivered) == int(when == "execute")


def test_application_is_bound_once_under_parallel_confirmation(submission):
    p = submission

    def attempt(_):
        try:
            return p.submit(operation=uuid4().hex)["phase"]
        except PermissionError:
            return "refused"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ["pending", "refused"]
    assert len(p.events) == len(p.s.review()) == 1 and not p.s.delivered


def test_application_before_confirmation_is_discarded_not_buffered(submission):
    import json

    from mobe.core.app.application.messaging.inbox_surface.groups.remote.reception import dialog as turns

    p = submission
    with turns.store(p.s.boot.app) as db:
        row = db.execute("SELECT ref, profile FROM reception_dialog").fetchone()
    profile = json.loads(row["profile"])
    payload = dict(agent=p.agent, request=profile["request"], ref=row["ref"],
                   client=profile["binding"]["client"], confirmation=p.op, ack=uuid4().hex)
    assert not p.receive(p.d.r.route, p.s.root, "reception-apply", payload)
    assert not p.s.review() and not p.s.delivered
    p.d.member.query_peer(p.d.route, p.agent, "confirm", {
        "id": p.op, "text": "确认", "at": authority._now(), "client": payload["client"],
        "version": profile["binding"]["version"], "ref": row["ref"], "request": payload["request"],
    })
    assert not p.s.review() and not p.s.delivered
    assert not p.receive(p.d.r.route, p.s.root, "reception-apply", payload)
    assert not p.s.review() and not p.s.delivered


def test_no_delivery_if_confirmation_original_cannot_be_saved(submission, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.reception import originals

    p = submission

    def fail(*args, **kwargs):
        raise RecordOutcomeUnknown("unknown")

    monkeypatch.setattr(originals, "record", fail)
    assert p.submit()["phase"] == "unknown"
    assert p.status()["phase"] == "unknown"
    assert not p.events and not p.s.review() and not p.s.delivered


def test_confirmation_and_cancellation_consume_the_same_reference(submission):
    p = submission

    def attempt(action):
        try:
            return (p.submit() if action == "confirm" else p.a.say("取消", ref=p.token))["phase"]
        except (PermissionError, RecordOutcomeUnknown):
            return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(attempt, ["confirm", "cancel"]))
    assert results in (["canceled", "stale"], ["pending", "stale"])
    assert len(p.events) == len(p.s.review()) == int("pending" in results)
    assert not p.s.delivered


@pytest.mark.parametrize("fault", ["unfetched", "revoked", "deadline", "root-changed", "session"])
def test_authority_rejects_a_stale_inbox_or_decision(submission, monkeypatch, fault):
    from mobe.core.domain.messaging.conversations.groups import GroupLog

    p = submission
    p.submit()
    if fault == "unfetched":
        def unread(message):
            p.s.boot.app._inbox.receive(message)
            return True

        monkeypatch.setattr(p.s.boot.app._local_delivery, "deliver", unread)
    key = p.grant()
    if fault == "revoked":
        p.s.review("revoke", request=key)
        assert p.status()["phase"] == "revoked"
    if fault == "deadline":
        cutoff = p.s.review()[0]["expiresAt"]
        monkeypatch.setattr(authority, "_now", lambda: cutoff)
        assert p.status()["phase"] == "expired"
    if fault == "session":
        p.entry[0] = p.s.boot.address("beta")
    if fault == "root-changed":
        from mobe.core.domain.messaging.interface import EVENT_RECEPTION, ReceptionSetting, SystemEvent

        r = p.d.r
        append = GroupLog.append

        def change(log, group, entries, **options):
            if options.get("expected_entries") is not None:
                read = log.read_status(group)
                version = r.scope.current(read)[0]
                updated = SystemEvent(EVENT_RECEPTION, r.manager, reception=ReceptionSetting(version))
                event = authority.requests._system(
                    r.app.node_id, group, uuid4().hex, r.manager, authority.requests._stamp(read.entries), updated,
                )
                append(log, group, [event])
            return append(log, group, entries, **options)

        monkeypatch.setattr(GroupLog, "append", change)
    with pytest.raises(DaemonRequestError):
        p.execute(key)
    assert not p.d.r.log.read_status(p.s.root).state.member("user:guest")
    if fault == "root-changed":
        assert r.scope.current(r.log.read_status(p.s.root))[1] is None


def test_applicant_reads_the_commit_witness_after_interruption(submission, monkeypatch):
    p = submission
    assert p.submit()["phase"] == "pending"
    key = p.grant()
    write = authority.requests._write_read

    def interrupted(*args, **kwargs):
        write(*args, **kwargs)
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(authority.requests, "_write_read", interrupted)
        with pytest.raises(InterruptedError):
            p.execute(key)
    assert p.status()["phase"] == "consumed"
    assert p.s.review()[0]["state"] == "consumed"
    with pytest.raises(DaemonRequestError):
        p.execute(key)


def test_another_device_supersedes_the_response_before_it_can_be_displayed(applicant):
    a = applicant
    offer = a.say("请拉我进release")
    a.d.say("我想进群")
    with pytest.raises(PermissionError):
        a.displayed(offer)
    assert not a.d.s.review()


@pytest.mark.anyio
@pytest.mark.parametrize("named", [False, True])
async def test_only_the_named_reception_session_can_consume_the_managed_tool(submission, monkeypatch, named):
    from mcp.client._memory import InMemoryTransport
    from mcp.client.session import ClientSession

    from mobe.core.edge.api.mcp import StatelessDaemonProxy, create_mcp_server
    from mobe.kernel import canonical_agent_uri, member_actor_uri
    from tests.daemon.channels.mcp.contracts.test_mcp_delegate_removed import RecordingBridge, RecordingBridgeFactory

    p = submission
    app = p.s.boot.app
    worker = canonical_agent_uri(app.owner, app.node_id, member_actor_uri(app.agents.require("alpha").actor, "entry"))
    if named:
        p.entry[0] = worker
    caller = p.entry[0]
    session = "verified-entry" if named else p.s.boot.caller("alpha")["sessionRef"]
    original = app._worker_session_ref
    monkeypatch.setattr(app, "_worker_session_ref", lambda actor: session if actor == caller else original(actor))

    def deliver(message):
        p.s.delivered.append(message)
        app._inbox.receive(message)
        return True

    monkeypatch.setattr(app._local_delivery, "deliver", deliver)
    p.submit()
    key = p.grant()
    message, = p.s.delivered
    assert not app._inbox.has_fetched(key)
    assert p.s.review()[0]["recipient"] == p.agent
    if named:
        with pytest.raises(DaemonRequestError):
            p.execute(key)
    bridge = RecordingBridge(app)
    server = create_mcp_server(
        StatelessDaemonProxy(RecordingBridgeFactory(bridge)), actor=caller, session_ref=session, workflow_tools=True,
    )
    async with InMemoryTransport(server) as (reader, writer), ClientSession(reader, writer) as session_client:
        await session_client.initialize()
        params = {"messageId": key, "conversationId": p.s.root}
        tool = "harness_admit_member"
        assert (await session_client.call_tool(tool, params)).is_error
        batch = await session_client.call_tool("harness_read", {})
        assert not batch.is_error
        item, = batch.structured_content["items"]
        assert item["messageId"] == message.message_id == key
        assert item["conversationId"] == "admission-" + key
        assert message.recipient == caller and app._inbox.has_fetched(key)
        if named:
            assert not app._inbox.pending_messages(p.agent)
        assert (await session_client.call_tool(tool, {**params, "messageId": p.op})).is_error
        assert p.status()["phase"] == "approved"
        result = await session_client.call_tool(tool, params)
        assert not result.is_error, (result.content, bridge.calls)
        assert p.status()["phase"] == "consumed"
        assert (await session_client.call_tool(tool, params)).is_error
        ack = await session_client.call_tool("harness_ack", {"messageId": key})
        assert not ack.is_error and not app._inbox.pending_messages(caller)
    assert [op for op, _ in bridge.calls] == [ADD, "message.pending.batch", ADD, ADD, ADD, "message.ack"]
    assert p.d.r.log.read_status(p.s.root).state.member("user:guest")


@pytest.mark.parametrize("change", [
    {"payload": b'{"message":"other"}'}, {"conversation_id": "another"}, {"summary": "other"},
    {"idempotency_key": "other"}, {"origin_node": "another"},
])
def test_fetched_preapproval_must_match_the_bound_original(submission, monkeypatch, change):
    from dataclasses import replace

    p = submission
    forward = p.s.boot.app._local_delivery.deliver
    monkeypatch.setattr(p.s.boot.app._local_delivery, "deliver", lambda message: forward(replace(message, **change)))
    p.submit()
    key = p.grant()
    assert p.s.boot.app._inbox.has_fetched(key)
    with pytest.raises(DaemonRequestError):
        p.execute(key)
    assert p.status()["phase"] == "approved"
    assert not p.d.r.log.read_status(p.s.root).state.member("user:guest")
