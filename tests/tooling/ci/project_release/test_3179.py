"""The assistant must propose the actual creation request and never act on a stale one."""

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def suite(monkeypatch):
    product = Path(__file__).resolve().parents[4] / "contract/e2e/product"
    monkeypatch.syspath_prepend(str(product.parent))
    monkeypatch.syspath_prepend(str(product))
    return importlib.import_module("suite_3179")


def test_creation_plan_uses_the_current_input(suite):
    text = "请创建 Agent Reports，职责是整理笔记，资料路径为 /new folder，请先给出方案。"
    with importlib.import_module("contract.e2e.product.provider").ConversationProvider() as model:
        suite.enable_proposals(model)
        messages = [{"role": "user", "content": text}]
        _, plan = model.turn({"messages": messages})
        assert all(word in plan for word in ("Reports", "整理笔记", "/new folder", "确认创建"))
        assert "Notes" not in plan
        messages.append({"role": "user", "content": "另一件事"})
        assert model.turn({"messages": messages})[1] != plan
        messages.append({"role": "tool", "content": [{"text": text}]})
        assert model.turn({"messages": messages})[1] == plan
