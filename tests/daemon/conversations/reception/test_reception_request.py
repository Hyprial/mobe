"""Exercise both request projections with an authenticated caller and two isolated history stores."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote.reception import client
from mobe.core.app.application.messaging.inbox_surface.history import receipts
from mobe.kernel import DaemonRequestError
from tests.daemon.conversations.group_requests.group_request_support import OWNER
from tests.daemon.conversations.group_sharing.test_admission_authority import service as service
from tests.daemon.conversations.group_sharing.test_remote_members import ADD
from tests.daemon.conversations.group_surfaces.surface_support import http_call, http_server
from tests.daemon.conversations.reception.test_reception_applicant import applicant as applicant
from tests.daemon.conversations.reception.test_reception_dialog import dialog as dialog
from tests.daemon.conversations.reception.test_reception_scope import reception as reception
from tests.support.golden.app import golden_daemon as golden_daemon


METHOD = "conversations.reception"


@pytest.fixture
def rpc(applicant, monkeypatch):
    a = applicant
    daemon = a.daemon.app
    guest = a.app
    guest._history_caller = daemon._history_caller
    guest.mobe_home = daemon.mobe_home
    guest._consumer_read_keys = daemon._consumer_read_keys
    guest._bound_inbox_uid = lambda: a.d.route.local["uid"]
    monkeypatch.setattr(daemon, "_bound_inbox_uid", guest._bound_inbox_uid)
    monkeypatch.setattr(receipts, "read_login_generation", lambda home: a.session[1])
    monkeypatch.setattr(client, "operator_binding", receipts.operator_binding)
    handle = type(daemon).handle_reception
    monkeypatch.setattr(daemon, "handle_reception", lambda p, origin: handle(guest, p, origin))
    server = http_server(a.daemon)
    target = dict(recipient=a.d.agent, org=a.d.route.org)

    def call(action, **kwargs):
        status, envelope = http_call(server, METHOD, {**target, "action": action, **kwargs})
        assert status == 200 and envelope["ok"], envelope
        return envelope["result"]

    def send(text, **kwargs):
        return call("send", operation=uuid4().hex, text=text, **kwargs)

    def viewed(turn):
        return dict(document=turn["document"], replyId=turn["replyId"])

    def show(turn):
        shown = call("displayed", **viewed(turn))
        assert shown["phase"] == "displayed"
        return {**viewed(turn), "receipt": shown["receipt"]}

    def empty():
        docs = getattr(a.d.r.app, "_conversation_documents", None)
        return docs is None or not docs.known_cells()

    return SimpleNamespace(**locals())


@pytest.mark.parametrize("stage", ["display", "confirm"])
@pytest.mark.parametrize("change", ["duplicate", "already-joined"])
def test_recheck_the_offered_group_before_starting_an_application(rpc, stage, change):
    r = rpc
    offer = r.send("请拉我进release")
    assert offer["phase"] == "offered"
    seen = r.show(offer) if stage == "confirm" else None
    s = r.a.d.s
    if change == "duplicate":
        s.boot.create(["beta"], title="release", key="no-opt-in")
    else:
        s.boot.call(ADD, conversationId=s.root, member="org/support/user:guest", idempotencyKey="here")
    if seen:
        result = r.send("确认", **seen)
    else:
        result = r.call("displayed", **r.viewed(offer))
    assert result == {"ok": True, "phase": "invalid"}
    assert r.call("result")["phase"] == "none"
    assert r.send("我想进群")["phase"] == "prompt"
    assert not s.review() and not s.delivered


def test_operator_http_round_trip_and_original_status_lookup(rpc):
    r = rpc
    assert r.call("result")["phase"] == "none"
    assert r.send("你好")["phase"] == "ordinary"
    assert r.empty()
    prompt = r.send("我想进群")
    assert prompt["phase"] == "prompt"
    offer = r.send("release", **r.show(prompt))
    assert offer["phase"] == "offered"
    assert not r.a.d.s.review() and not r.a.d.s.delivered
    result = r.send("确认", **r.show(offer))
    assert result["phase"] == "pending"
    assert len(r.a.d.s.review()) == 1 and not r.a.d.s.delivered
    assert r.call("result")["phase"] == "pending"
    assert r.call("result", **r.viewed(offer))["phase"] == "pending"
    r.a.session[1] += 1
    assert r.call("result")["phase"] == "none"
    assert len(r.a.d.s.review()) == 1


@pytest.mark.parametrize("field", ["actor", "from", "onBehalfOf", "sessionRef", "displayed", "trustedOrigin", "account"])
def test_http_rejects_caller_and_view_claims_before_processing(rpc, field):
    request = dict(**rpc.target, action="send", text="我想进群", operation=uuid4().hex)
    status, _ = http_call(rpc.server, METHOD, {**request, field: "caller"})
    assert status == 400
    assert rpc.empty()


@pytest.mark.parametrize("origin", ["worker", "session", "adapter", "daemon", None])
def test_untrusted_origins_never_dispatch(rpc, origin):
    params = {**rpc.target, "action": "send", "text": "我想进群", "operation": uuid4().hex, "from": OWNER}
    with pytest.raises(DaemonRequestError) as caught:
        rpc.daemon.handle(METHOD, params, _trusted_message_origin=origin)
    assert caught.value.code in {"CALLER_NOT_AUTHORIZED", "SENDER_NOT_AUTHENTICATED"}
    assert rpc.empty()


@pytest.mark.parametrize("fault", ["no-receipt", "wrong-document", "other-reply", "changed-login", "forgotten",
                                   "free-form", "new-view", "expired"])
def test_receipt_does_not_authorize_arbitrary_confirmations(rpc, fault):
    r = rpc
    offer = r.send("请拉我进release")
    association = r.show(offer)
    if fault == "no-receipt":
        association.pop("receipt")
    if fault == "wrong-document":
        association["document"] = "c." + "a" * 26
    if fault == "other-reply":
        association["replyId"] = uuid4().hex
    if fault == "changed-login":
        r.a.session[1] += 1
    if fault == "forgotten":
        assert r.call("forget", **r.viewed(offer))["phase"] == "forgotten"
    if fault == "new-view":
        r.send("我想进群")
    if fault == "expired":
        r.a.d.s.boot.advance(301_000)
    status, response = http_call(r.server, METHOD, dict(
        **r.target, action="send", operation=uuid4().hex, text="我确认" if fault == "free-form" else "确认", **association,
    ))
    assert status in (400, 403) or response["result"]["phase"] == "invalid"
    assert association.get("receipt", "private") not in str(response)
    assert not r.a.d.s.review() and not r.a.d.s.delivered


def test_managed_agent_and_operator_acting_for_it_are_excluded(rpc):
    p = {**rpc.target, "action": "send", "text": "我想进群", "operation": uuid4().hex}
    actor = rpc.daemon.agents.require("alpha").uri
    for caller in ({"from": actor, "sessionRef": rpc.a.d.s.boot.caller("alpha")["sessionRef"]},
                   {"from": OWNER, "onBehalfOf": actor}):
        with pytest.raises(DaemonRequestError) as caught:
            rpc.daemon.handle(METHOD, {**p, **caller}, _trusted_message_origin="ipc")
        assert caught.value.code in {"CALLER_NOT_AUTHORIZED", "STALE_SESSION", "INVALID_ARGUMENT"}
    assert rpc.empty()


def test_ipc_and_http_never_admit_a_confirmation_reference_to_ordinary_send(rpc):
    p = dict(to=rpc.a.d.agent, message="确认", summary="确认", receipt=uuid4().hex)
    status, _ = http_call(rpc.server, "message.send", p)
    assert status == 400
    with pytest.raises(DaemonRequestError) as caught:
        rpc.daemon.handle("message.send", {**p, "from": OWNER}, _trusted_message_origin="ipc")
    assert caught.value.code == "INVALID_ARGUMENT"
    assert not rpc.a.d.s.delivered and not rpc.a.d.s.review()


@pytest.mark.parametrize("fault", ["not-published", "no-channel", "old-peer", "old-agent"])
def test_no_reception_capability_preserves_the_ordinary_send_before_a_private_turn(rpc, monkeypatch, fault):
    r = rpc
    if fault == "not-published":
        r.a.d.r.targets.clear()
    if fault == "no-channel":
        monkeypatch.setattr(r.guest, "_direct_messages", None)
    if fault == "old-peer":
        monkeypatch.setattr(r.a.d.s.bus, "query", lambda *args, **kwargs: [])
    if fault == "old-agent":
        r.a.d.r.live.clear()
    assert r.send("我想进群") == {"ok": True, "phase": "ordinary"}
    assert r.empty() and not r.a.d.s.review()


def test_losing_a_turn_after_dispatch_never_falls_back_to_ordinary(rpc, monkeypatch):
    r = rpc
    bus = r.a.d.s.bus
    query = bus.query

    def drop(key, frame, **kwargs):
        responses = query(key, frame, **kwargs)
        return responses if r.empty() else []

    monkeypatch.setattr(bus, "query", drop)
    status, result = http_call(r.server, METHOD, dict(
        **r.target, action="send", operation=uuid4().hex, text="我想进群",
    ))
    assert status != 200 and result["code"] == "SUBMIT_OUTCOME_UNKNOWN", result
    assert len(r.a.d.rows()) == 2 and not r.a.d.s.review()


def test_result_names_the_accepted_group_only_after_it_was_executed(rpc, monkeypatch):
    r, d = rpc, rpc.a.d
    s = d.s
    monkeypatch.setattr(d.r.scope, "live_entry", lambda app, agent: (agent, d.r.live[agent]))
    offer = r.send("请拉我进release")
    r.send("确认加入", **r.show(offer))
    item, = s.review()
    key = item["request"]
    assert r.call("result") == {"ok": True, "phase": "pending"}
    s.boot.advance()
    s.review("approve", request=key)
    assert r.call("result") == {"ok": True, "phase": "approved"}
    s.boot.call("conversations.members.add", "alpha", conversationId=s.root,
                member="application:" + key, idempotencyKey=key)
    assert r.call("result") == {"ok": True, "phase": "consumed", "groupId": s.root}
    assert len(s.review()) == len(s.delivered) == 1
