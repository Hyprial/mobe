"""A direct ``message.send`` over HTTP keeps its published contract (slice GH).

Written on the base commit before any GH code, and green there: the HTTP
projection of ``message.send`` (its OpenAPI operation and its method entry,
as canonical JSON digests) and the listener's answers for a direct send, a
body without ``to``, a body with ``mentions`` or ``replyTo``, and ``to``
with a group id.  Group posts over HTTP must not move a byte of any of these.

2026-11-21 起投影里多了 x-mobe-mock-echo（预览引擎的回显声明），摘要随之更新。
2026-11-24（I7a）：``PROXY_SEND_REFUSED`` 退出 ``message.send`` 声明的错误，摘要随之更新。
2026-11-24（I4b）：``route:`` 入口的错误码与 ``routeDelivery``/``chatId``/``fanoutOf`` 退出声明，摘要随之更新。
2026-11-24（channel 能力退役）：``CHANNEL_NOT_AUTHORIZED`` 退出 ``message.send`` 声明的错误，摘要随之更新。
2026-12-03（产品改名）：摘要覆盖的文本里有产品名（``x-mobe-methods`` 键等），摘要随之更新；
改名前的两个对象把产品名换掉之后与现在的对象逐字节相同，投影本身没有变化。
2026-12-13（feed/recap 切片 4a 提交 1b，#746）：``message.send`` 增加可选的
``kind``（``message`` | ``recap``）与 ``tags``，必填键与直发行为不变，摘要随之更新。
2026-12-16（KP-463）：HTTP 单目标允许已核验的远端成员 UID，保留 Agent 地址和身份注入规则。
2026-12-20（#1308）：操作与方法均声明 90 秒时限，成员核验和派发共享该时限。
2026-12-21（#1550）：``SUBMIT_OUTCOME_UNKNOWN`` 的错误数据增加 ``commitState``，``target`` 与
``messageId`` 不再必填：错误数据只有两种形状，用户投递带 ``target`` 与 ``messageId``，群发送带
``commitState``。请求与成功结果不变，摘要随之更新。
2026-12-23：登记 ``INBOX_CONTENT_INVALID``，摘要随之更新。
2026-12-24（#2513）：``TARGET_UNRESOLVED`` 的错误数据增加可选的 ``reason``，摘要随之更新。
2026-12-24（#2693）：``CONVERSATION_NOT_MEMBER`` 的错误数据增加可选的 ``removed`` 原因，摘要随之更新。
2026-12-26（#2992）：``onBehalfOf`` 退出 ``message.send`` 声明参数，HTTP 投影不变，方法条目摘要随之更新。
"""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.edge.api.interface import daemon_openapi
from tests.daemon.conversations.group_messages.group_message_support import make_group
from tests.daemon.conversations.group_requests.group_request_support import group_daemon
from tests.daemon.conversations.group_surfaces.surface_support import (
    OWNER_ADDRESS,
    http_call,
    http_server,
)
from tests.support.golden.app import golden_daemon as golden_daemon

OPERATION_SHA256 = "9fa0bd191f17ce3ba9a464e85c5c14f5b2fed45dffcf8aee5bd6c1257c6f063a"
METHOD_ENTRY_SHA256 = "65c75055fda0ef346d4352766b8a925cfa4a99125fafdacf2f25680665574f32"
KEY = "direct-http-pin-key-0001"


def _digest(value: Any) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_the_message_send_http_projection_stays_pinned() -> None:
    document = daemon_openapi()
    operation = document["paths"]["/daemon/request/message.send"]
    [entry] = [item for item in document["x-mobe-methods"] if item["name"] == "message.send"]
    schema = operation["post"]["requestBody"]["content"]["application/json"]["schema"]

    assert sorted(schema["properties"]) == [
        "actor", "conversationId", "idempotencyKey", "kind", "message", "summary", "tags", "to",
    ]
    assert schema["required"] == ["to", "message", "summary", "idempotencyKey"]
    assert operation["post"]["x-mobe-timeout-seconds"] == entry["timeoutSeconds"] == 90
    assert (_digest(operation), _digest(entry)) == (OPERATION_SHA256, METHOD_ENTRY_SHA256)


@pytest.mark.parametrize(("data", "valid"), [
    ({"target": "user:a", "messageId": "m1"}, True),
    ({"commitState": "saved"}, True),
    ({"commitState": "unknown"}, True),
    ({}, False),
    ({"target": "user:a"}, False),
    ({"messageId": "m1"}, False),
    ({"commitState": "maybe"}, False),
    ({"commitState": "saved", "target": "user:a"}, False),
    ({"commitState": "saved", "messageId": "m1"}, False),
    ({"commitState": "unknown", "target": "user:a"}, False),
    ({"commitState": "unknown", "messageId": "m1"}, False),
    ({"commitState": "saved", "target": "user:a", "messageId": "m1"}, False),
])
def test_an_unknown_send_carries_a_whole_receipt_or_a_commit_state(data, valid) -> None:
    [entry] = [item for item in daemon_openapi()["x-mobe-methods"] if item["name"] == "message.send"]
    [error] = [item for item in entry["errors"] if item["code"] == "SUBMIT_OUTCOME_UNKNOWN"]
    assert Draft202012Validator(error["dataSchema"]).is_valid(data) is valid


def _direct(booted, **extra: Any) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    return {"to": [booted.address("alpha")], "message": "hello alpha",
            "summary": "hello alpha", "idempotencyKey": KEY, **extra}


def test_a_direct_http_send_is_answered_as_before(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    server = http_server(booted)

    status, payload = http_call(server, "message.send", _direct(booted))

    assert status == 200, payload
    result = payload["result"]
    [delivery] = result["deliveries"]
    assert (result["ok"], result["actingPrincipal"], result["operationId"]) == (
        True, OWNER_ADDRESS, KEY,
    )
    assert (delivery["target"], delivery["accepted"]) == (booted.address("alpha"), True)
    assert sorted(payload) == ["dispatch", "method", "ok", "requestId", "result", "schemaVersion"]
    assert payload["dispatch"] == "dispatched"


def test_direct_http_send_reports_content_refusal_per_target(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    server = http_server(booted)
    inbox = booted.app._inbox
    submit = inbox.submit
    generation = inbox.generation
    with monkeypatch.context() as patch:
        patch.setattr(inbox, "submit", lambda item, **kwargs: submit(
            replace(item, summary=7), **kwargs,
        ))
        status, refused = http_call(server, "message.send", _direct(booted))

    assert status == 200, refused
    result = refused["result"]
    delivery, = result["deliveries"]
    assert result["ok"] is False
    assert (delivery["accepted"], delivery["queued"], delivery["code"]) == (
        False, False, "INBOX_CONTENT_INVALID",
    )
    assert inbox.pending_messages(booted.address("alpha")) == ()
    assert inbox.generation == generation
    status, retried = http_call(server, "message.send", _direct(booted))
    assert status == 200, retried
    assert retried["result"]["ok"] is True
    assert retried["result"]["messageId"] == result["messageId"]


def _refusal(message: str, *, dispatch: str = "not-dispatched") -> tuple[int, dict[str, Any]]:
    return 400, {"schemaVersion": 1, "ok": False, "requestId": "req-1",
                 "code": "INVALID_ARGUMENT", "message": message, "dispatch": dispatch,
                 "method": "message.send"}


def test_the_direct_http_refusals_are_unchanged(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    server = http_server(booted)
    group = make_group(booted)
    without_to = {key: value for key, value in _direct(booted).items() if key != "to"}

    answers = {
        "no-to": http_call(server, "message.send", without_to),
        "no-to-group": http_call(server, "message.send", {**without_to, "conversationId": group}),
        "mentions": http_call(server, "message.send", _direct(booted, mentions=[OWNER_ADDRESS])),
        "reply-to": http_call(server, "message.send", _direct(booted, replyTo="m-1")),
        "to-and-group": http_call(server, "message.send", _direct(booted, conversationId=group)),
    }

    assert answers == {
        "no-to": _refusal("message.send params do not match the declared schema at <root>"),
        "no-to-group": _refusal("message.send params do not match the declared schema at <root>"),
        "mentions": _refusal("daemon session identity is not accepted over HTTP: mentions"),
        "reply-to": _refusal("daemon session identity is not accepted over HTTP: replyTo"),
        "to-and-group": _refusal("the daemon refused the request", dispatch="dispatched"),
    }
