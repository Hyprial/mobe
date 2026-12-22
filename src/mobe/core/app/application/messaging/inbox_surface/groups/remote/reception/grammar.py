"""Closed grammar for a single, complete private message."""

import re


CONFIRM = ("确认", "确认加入")
CANCEL = ("取消", "不加入", "不想加入", "不用了", "不", "否", "算了", "先不加入")
ASK = ("我想进群", "我想加入群聊", "请拉我进群")
_PREFIXES = ("请拉我进", "我想加入", "请让我加入")
PROMPT = "请告诉我群的完整名称"
UNAVAILABLE = "无法唯一核对，请联系创建者。"
_AMBIGUOUS = re.compile(r"[，,。;；、？！?!/|>“”\"‘’\n\r]|转发|例如|示例|或者|以及|还有|同时|然后|和|或|再拉|不要|不想|别拉")


def parse(text, *, prompted=False):
    if text in ASK:
        return "prompt", None
    if text in CONFIRM:
        return "confirm", None
    if text in CANCEL:
        return "cancel", None
    explicit = next((prefix for prefix in _PREFIXES if text.startswith(prefix)), None)
    if not explicit and not prompted:
        raise PermissionError
    title = text[len(explicit):] if explicit else text
    if not title or len(title) > 200 or not text.isprintable() or _AMBIGUOUS.search(title):
        raise PermissionError
    if not explicit and (title.startswith(_PREFIXES) or title in ASK + CONFIRM + CANCEL):
        raise PermissionError
    return "title", title


def restatement(org, agent, title, root, owner, org_name):
    def isolate(value):
        if not value or not value.isprintable():
            raise PermissionError
        return "\u2068" + value + "\u2069"

    label = isolate(org)
    if org_name and org_name != org:
        label = f"{isolate(org_name)}（{label}）"
    return (f"你想加入组织 {label} 的「{isolate(title)}」，创建者是 {isolate('@' + owner)}。\n"
            f"群编号 {isolate(root)}\n接待 Agent {isolate(agent)}\n"
            "回复“确认”或“确认加入”，我会把你的账号和本次申请交给创建者审批。"
            "5 分钟内有效，你也可以回复“取消”。")
