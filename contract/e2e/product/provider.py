"""Answer from the model's actual input. Never infer an answer from a test ID, caller or turn number."""

from __future__ import annotations

import json
import re

from _fake_provider import FakeProvider


PAIR = re.compile(r"(松果|铅笔|红茶|咖啡|买菜|还书)\s*、\s*(松果|铅笔|红茶|咖啡|买菜|还书)")
PROMPT = re.compile(r"倒序|反过来|探针-[a-f0-9]{12}|" + PAIR.pattern)


def answer(messages):
    pair = None
    result = "请提供两件物品"
    for row in messages:
        if row.get("role") not in ("user", "tool"):
            continue
        content = json.dumps(row.get("content"), ensure_ascii=False)
        for match in PROMPT.finditer(content):
            if match[0].startswith("探针-"):
                result = match[0]
                continue
            if match[1]:
                pair = match.groups()
            if pair:
                first, second = pair if match[1] else pair[::-1]
                result = f"1. {first}\n2. {second}"
    return result


class ConversationProvider(FakeProvider):
    def turn(self, body):
        messages = body["messages"]
        start = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
        return {**body, "messages": messages[start:]}, answer(messages)
