"""The local model must answer the actual prompt and only settle the current turn."""

import importlib
import json
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest


@pytest.fixture
def provider(monkeypatch):
    e2e = Path(__file__).resolve().parents[4] / "contract/e2e"
    monkeypatch.syspath_prepend(str(e2e))
    return importlib.import_module("contract.e2e.product.provider")


def user(text):
    return {"role": "user", "content": text}


def test_context_depends_on_messages_and_not_the_caller(provider):
    first = user("请编号：松果、铅笔")
    second = user("红茶、咖啡")
    reverse = user("倒序")
    assert provider.answer([first]) == "1. 松果\n2. 铅笔"
    assert provider.answer([first, reverse]) == "1. 铅笔\n2. 松果"
    assert provider.answer([first, second, reverse]) == "1. 咖啡\n2. 红茶"
    duplicate = {"role": "tool", "content": "倒序"}
    assert provider.answer([first, reverse, duplicate]) == "1. 铅笔\n2. 松果"
    assert provider.answer([reverse]) == "请提供两件物品"
    assert provider.answer([{"role": "assistant", "content": "松果、铅笔"}, reverse]) == "请提供两件物品"
    assert provider.answer([first, user("探针-123456abcdef")]) == "探针-123456abcdef"


def test_stream_uses_the_current_message_id_and_previous_context(provider):
    old, new = str(uuid4()), str(uuid4())
    request = {
        "tools": [{"type": "function", "function": {"name": "harness_reply"}}],
        "messages": [
            user("松果、铅笔 messageId " + old),
            {"role": "assistant", "tool_calls": [{"function": {"name": "harness_reply"}}]},
            user("倒序"),
            {"role": "tool", "content": "messageId " + new},
        ],
    }
    with provider.ConversationProvider(reply_to_harness_requests=True) as server:
        url = server.openai_base_url + "/chat/completions"
        with urlopen(Request(url, data=json.dumps(request).encode()), timeout=5) as response:
            stream = response.read().decode()
        assert len(server.requests) == 1
    chunks = [
        json.loads(line[6:])["choices"][0]["delta"]
        for line in stream.splitlines() if line.startswith("data: {")
    ]
    calls = [call["function"] for chunk in chunks for call in chunk.get("tool_calls", [])]
    assert calls[0]["name"] == "harness_reply"
    args = json.loads("".join(call.get("arguments", "") for call in calls))
    assert args["messageId"] == new
    assert args["message"] == "1. 铅笔\n2. 松果"
