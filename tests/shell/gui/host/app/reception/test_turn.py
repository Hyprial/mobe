"""A private display receipt belongs to one GUI session, target, and rendered reply."""

import json

import pytest

from tests.shell.gui.host.support import (
    FakeUpstream, Opened, catalog_payload, json_response, method_success, run_gateway,
)

METHOD = "conversations.reception"
PATH = "/daemon/request/" + METHOD
SECRET = "e" * 32
RECIPIENT = "agent:alice:node:worker"
DOC = "c." + "a" * 26
TARGET = {"recipient": RECIPIENT, "org": "support"}
OFFER = dict(action="send", operation="1" * 32, text="请拉我进release", **TARGET)
TURN = dict(document=DOC, replyId="2" * 32, **TARGET)
DISPLAY = dict(action="displayed", **TURN)
CONFIRM = dict(action="send", operation="3" * 32, text="确认", **TURN)


def drive(steps, *, expiry=2**52, fault=None):
    calls = []

    def method(request, body):
        params = json.loads(body)
        calls.append(params)
        action = params["action"]
        if action == "displayed":
            result = dict(ok=True, phase="displayed", receipt=SECRET)
        elif action == "forget":
            result = dict(ok=True, phase="forgotten")
        elif params.get("operation") == OFFER["operation"]:
            result = dict(ok=True, phase="offered", messageId=params["operation"], replyId=TURN["replyId"],
                          conversationId="dc." + "b" * 26, document=DOC, expiresAt=expiry)
        else:
            result = dict(ok=True, phase="pending")
        if fault:
            fault(params, result)
        payload = method_success(METHOD)
        payload["result"] = result
        return json_response(200, payload)

    upstream = FakeUpstream(method=method, catalog=catalog_payload(methods=[
        dict(name=METHOD, state="available", callable=True, mutates=True),
    ]))

    async def scenario(gateway):
        opened = await gateway.open()

        async def post(params, *, access=opened):
            return await gateway.call(PATH, method="POST", body=params, headers=access.headers())

        await steps(post, calls, gateway, opened)

    run_gateway(scenario, upstream=upstream)


def test_displayed_after_real_offer_and_consumed_once(capsys):
    async def steps(post, calls, gateway, opened):
        denied = await post(DISPLAY)
        assert denied.status == 400 and denied.json["code"] == "INVALID_ARGUMENT"
        assert denied.json["dispatch"] == "not-dispatched"
        assert (await post(CONFIRM)).status == 400
        assert not calls
        assert (await post(OFFER)).status == 200
        assert (await post(CONFIRM)).status == 400
        shown = await post(DISPLAY)
        assert shown.status == 200 and shown.json["result"] == {"ok": True, "phase": "displayed"}
        assert SECRET not in shown.raw and SECRET not in str(shown.headers)
        assert (await post(DISPLAY)).status == 400
        assert (await post(CONFIRM)).status == 200
        assert (await post(CONFIRM)).status == 400
        assert calls == [OFFER, DISPLAY, {**CONFIRM, "receipt": SECRET}]

    drive(steps)
    assert SECRET not in capsys.readouterr().err


@pytest.mark.parametrize("field,value", [
    ("receipt", SECRET), ("org", "elsewhere"), ("document", "c." + "d" * 26),
    ("recipient", "agent:alice:node:second"), ("replyId", "f" * 32),
])
def test_the_browser_cannot_introduce_a_receipt_or_transfer_it(field, value):
    async def steps(post, calls, gateway, opened):
        assert (await post(OFFER)).status == 200
        assert (await post({**DISPLAY, field: value})).status == 400
        assert (await post(DISPLAY)).status == 200
        assert (await post({**CONFIRM, field: value})).status == 400
        assert calls == [OFFER, DISPLAY]

    drive(steps)


@pytest.mark.parametrize("change", ["forget", "another-turn", "session"])
def test_leaving_or_rotating_forgets_unconsumed_replies(change):
    async def steps(post, calls, gateway, opened):
        assert (await post(OFFER)).status == 200
        assert (await post(DISPLAY)).status == 200
        if change == "session":
            control = next(v for v in opened.cookies.split("; ") if v.startswith("mobe_gui_control="))
            rotated = await gateway.call("/daemon/session", method="POST", body={},
                                         headers={"cookie": control, "x-mobe-view": opened.session["view"]})
            assert rotated.status == 200
            assert (await post(CONFIRM)).status in (401, 403, 409)
            opened = Opened(rotated)
        elif change == "another-turn":
            assert (await post({**OFFER, "operation": "4" * 32})).status == 200
        else:
            assert (await post(dict(action="forget", **TURN))).status == 200
        assert (await post(CONFIRM, access=opened)).status == 400
        assert not any("receipt" in params for params in calls)

    drive(steps)


@pytest.mark.parametrize("fault", ["expired", "different-operation", "wrong-reply", "exposed", "malformed-receipt", "unexpected-phase"])
def test_a_bad_result_never_grants_one_more_turn(fault):
    def corrupt(params, result):
        if params == OFFER:
            if fault == "exposed":
                result["receipt"] = SECRET
            if fault == "different-operation":
                result["messageId"] = "6" * 32
            if fault == "wrong-reply":
                result["replyId"] = "broken"
        if fault == "unexpected-phase" and params == DISPLAY:
            result.update(phase="pending")
        if fault == "malformed-receipt" and params == DISPLAY:
            result["receipt"] = "untrusted"

    async def steps(post, calls, gateway, opened):
        response = await post(OFFER)
        if fault in {"malformed-receipt", "unexpected-phase"}:
            assert response.status == 200
            response = await post(DISPLAY)
            assert "untrusted" not in response.raw
        assert SECRET not in response.raw
        assert response.status == 502
        assert response.json["code"] == "UPSTREAM_INVALID_RESPONSE"
        assert response.json["dispatch"] == "unknown"
        assert (await post(CONFIRM)).status == 400
        assert not any("receipt" in params for params in calls)

    drive(steps, expiry=1 if fault == "expired" else 2**52, fault=corrupt)


def test_reordered_turn_and_late_display_must_not_replace_the_current_one():
    from mobe.gui.host.envelope import HostFailure, encode_json
    from mobe.gui.host.upstream import RelayResult
    from mobe.gui.host.web.reception import ReceptionView

    def result(**fields):
        return RelayResult(200, {}, encode_json({"ok": True, "result": {"ok": True, **fields}}))

    view = ReceptionView()
    _, first = view.begin(OFFER, 0)
    _, second = view.begin({**OFFER, "operation": "9" * 32}, 1)
    expected = dict(phase="offered", replyId=TURN["replyId"], document=DOC, expiresAt=20)
    view.finish(second, result(**expected, messageId="9" * 32), 2)
    with pytest.raises(HostFailure):
        view.finish(first, result(**expected, messageId=OFFER["operation"]), 3)
    _, rendering = view.begin(DISPLAY, 4)
    with pytest.raises(HostFailure):
        view.begin(DISPLAY, 4)
    view.begin(dict(**TURN, action="forget"), 4)
    with pytest.raises(HostFailure):
        view.finish(rendering, result(phase="displayed", receipt=SECRET), 5)
    with pytest.raises(HostFailure):
        view.begin(CONFIRM, 6)
    assert view.current is None


def test_host_consumes_before_an_unconfirmed_request_and_rejects_expiry():
    from mobe.gui.host.envelope import HostFailure, encode_json
    from mobe.gui.host.upstream import RelayResult
    from mobe.gui.host.web.reception import ReceptionView

    def result(**fields):
        return RelayResult(200, {}, encode_json({"ok": True, "result": {"ok": True, **fields}}))

    view = ReceptionView()
    for end in (100, 99):
        _, slot = view.begin(OFFER, 0)
        view.finish(slot, result(phase="offered", replyId=TURN["replyId"], document=DOC, expiresAt=100,
                                 messageId=OFFER["operation"]), 1)
        _, showing = view.begin(DISPLAY, 2)
        view.finish(showing, result(phase="displayed", receipt=SECRET), 3)
        if end < 100:
            body, _ = view.begin(CONFIRM, end)
            assert json.loads(body)["receipt"] == SECRET
        with pytest.raises(HostFailure):
            view.begin(CONFIRM, end)
