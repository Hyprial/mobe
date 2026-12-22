"""One private conversation through the session host, API and two isolated record stores."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tests.daemon.conversations.group_sharing.test_remote_members import ADD
from tests.daemon.conversations.group_surfaces.surface_support import http_call
from tests.daemon.conversations.reception.test_reception_request import (
    METHOD, applicant as applicant, dialog as dialog, golden_daemon as golden_daemon,
    reception as reception, rpc as rpc, service as service,
)
from tests.shell.gui.host.support import FakeClock, FakeUpstream, Opened, catalog_payload, json_response, run_gateway


@pytest.mark.parametrize("finish", ["execute", "lost", "cancel", "reopen"])
def test_original_only_and_single_application_across_the_gui_host(rpc, monkeypatch, finish):
    s, d = rpc.a.d.s, rpc.a.d
    writer = rpc.daemon._conversation_placement.authority()
    identity = SimpleNamespace(writer=writer)
    monkeypatch.setattr(rpc.daemon, "_cell_runtime", SimpleNamespace(identity=identity), raising=False)
    monkeypatch.setattr(d.r.scope, "live_entry", lambda app, addr: (addr, d.r.live[addr]))
    calls = []
    secrets = []

    def relay(request, body):
        params = json.loads(body)
        name = request.url.path.split("/")[-1]
        status, payload = http_call(rpc.server, name, params)
        value = payload.get("result", {})
        if "receipt" in value:
            secrets.append(value["receipt"])
        if params.get("action") == "send":
            calls.append(params["operation"])
        if finish == "lost" and value.get("phase") == "pending" and params["action"] == "send":
            return json_response(200, {})
        return json_response(status, payload)

    upstream = FakeUpstream(method=relay, catalog=catalog_payload(methods=[
        dict(name=name, state="available", callable=True, mutates=name == METHOD)
        for name in [METHOD, "conversations.history", "conversations.list"]
    ]))

    async def scenario(gateway):
        session = await gateway.open()

        async def refresh():
            control = next(v for v in session.cookies.split("; ") if v.startswith("mobe_gui_control="))
            rotated = await gateway.call("/daemon/session", method="POST", body={},
                                         headers={"cookie": control, "x-mobe-view": str(session.session["view"])})
            assert rotated.status == 200 and rotated.json["generation"] != session.session["generation"]
            return Opened(rotated)

        async def request(body, *, method=METHOD, accepted=True):
            result = await gateway.call("/daemon/request/" + method, method="POST", body=body, headers=session.headers())
            assert "receipt" not in result.raw and all(item not in result.raw for item in secrets)
            if not accepted:
                assert result.status >= 400
                return result.json
            assert result.status == 200
            return result.json["result"]

        async def history(document, conversation):
            heads = await request({}, method="conversations.list")
            row, = heads["conversations"]
            assert row["peer"] == d.agent and row["conversationId"] == document
            assert row["legacyConversationId"] == conversation
            page = await request(dict(conversationId=document), method="conversations.history")
            assert page["recordAvailable"] and page["pageCompleteness"] == "complete"
            return page["entries"]

        prior = {}
        ids = []
        for text, phase in (("我想进群", "prompt"), ("release", "offered")):
            operation = uuid4().hex
            answer = await request(dict(**rpc.target, action="send", text=text, operation=operation, **prior))
            assert answer["phase"] == phase and answer["messageId"] == operation
            rows = await history(answer["document"], answer["conversationId"])
            ids.extend([operation, answer["replyId"]])
            assert [row["messageId"] for row in rows] == ids
            assert rows[-2]["message"] == text and rows[-2]["from"] == rpc.a.user
            assert rows[-1]["from"] == d.agent and rows[-1]["intent"] == "reply"
            assert ("完整名称" if phase == "prompt" else s.root) in rows[-1]["message"]
            prior = rpc.viewed(answer)
            shown = await request(dict(**rpc.target, action="displayed", **prior))
            assert shown == {"ok": True, "phase": "displayed"}
            assert not s.review() and not s.delivered
        assert len(set(secrets)) == 2
        operation = uuid4().hex
        text = "取消" if finish == "cancel" else "确认"
        params = dict(**rpc.target, action="send", operation=operation, text=text, **prior)
        if finish == "reopen":
            session = await refresh()
            assert (await request(params, accepted=False))["code"] == "INVALID_ARGUMENT"
            assert len(calls) == 2 and not s.review() and not s.delivered
            return
        sent = await request(params, accepted=finish != "lost")
        assert calls == [ids[0], ids[2], operation]
        if finish == "cancel":
            assert sent["phase"] == "canceled" and not s.review() and not s.delivered
            return
        if finish == "lost":
            assert sent["dispatch"] == "unknown"
            session = await refresh()
        else:
            assert sent["phase"] == "pending"
        assert (await request(params, accepted=False))["code"] == "INVALID_ARGUMENT"
        rows = await history(answer["document"], answer["conversationId"])
        assert [row["messageId"] for row in rows] == [*ids, operation]
        read = dict(**rpc.target, action="result")
        assert (await request(read))["phase"] == "pending"
        item, = s.review()
        assert not s.delivered and not s.first.local().read_status(s.root).state.member("user:guest")
        key = item["request"]
        s.boot.advance()
        s.review("approve", request=key)
        assert (await request(read))["phase"] == "approved"
        assert not s.first.local().read_status(s.root).state.member("user:guest")
        message, = s.delivered
        assert message.message_id == key and key not in ids and key != operation
        s.boot.call(ADD, "alpha", conversationId=s.root, member="application:" + key, idempotencyKey=key)
        assert (await request(read)) == {"ok": True, "phase": "consumed", "groupId": s.root}
        assert s.first.local().read_status(s.root).state.member("user:guest")
        assert len(calls) == 3 and len(s.review()) == len(s.delivered) == 1

    run_gateway(scenario, upstream=upstream, clock=FakeClock())
