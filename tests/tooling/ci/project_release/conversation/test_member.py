"""A conversation reply must be grounded in the real worker read and its own session."""
from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def member(monkeypatch):
    e2e = Path(__file__).resolve().parents[5] / "contract/e2e"
    monkeypatch.syspath_prepend(str(e2e))
    monkeypatch.syspath_prepend(str(e2e / "product"))
    return importlib.import_module("_conversation_member")


@pytest.fixture
def exchange(member, monkeypatch):
    read = {"to": "actor", "messageId": "q", "body": "question", "from": "owner"}
    receipt = {"ok": True, "acknowledged": True, "replied": True, "messageId": "q", "replyMessageId": "r"}
    daemon = SimpleNamespace(env={"PATH": "tools"}, executable="mobe")
    model = SimpleNamespace(received=lambda actor: [read])
    calls = []

    def run(worker, *args, **kwargs):
        calls.append((worker.env, args))
        return 0, "", "", receipt

    monkeypatch.setattr(member, "run_cli", run)
    monkeypatch.setattr(member, "wait", lambda description, probe, accept, timeout: probe())
    task = {"mid": "q", "question": "question", "answer": "answer", "inbox": "owner"}
    return lambda: member.reply(daemon, model, "actor", "session", task), read, receipt, calls


def test_reply_uses_the_session_that_received_the_exact_question(exchange):
    reply, _, _, calls = exchange
    assert reply() == {"id": "r", "original": "q", "ack": True}
    assert calls == [
        (
            {"PATH": "tools", "MOBE_WORKER_ACTOR": "actor", "MOBE_WORKER_SESSION_REF": "session"},
            ("message", "reply", "q", "--from", "actor", "--summary", "answer", "answer", "--json"),
        )
    ]


@pytest.mark.parametrize("key", ["messageId", "to", "body", "from"])
def test_unrelated_or_incomplete_read_never_authorizes_an_answer(exchange, key):
    reply, read, _, calls = exchange
    read[key] = "unrelated"
    with pytest.raises(AssertionError):
        reply()
    assert calls == []


@pytest.mark.parametrize("key,value", [
    ("messageId", "unrelated"), ("replyMessageId", ""), ("replyMessageId", "q"),
    ("acknowledged", False), ("replied", False), ("ok", False),
])
def test_wrong_ack_or_unbound_reply_cannot_prove_delivery(exchange, key, value):
    reply, _, receipt, calls = exchange
    receipt[key] = value
    with pytest.raises(AssertionError):
        reply()
    assert len(calls) == 1


def test_refuse_an_unrelated_home_before_any_worker_setup(member, monkeypatch, tmp_path):
    monkeypatch.setenv("MOBE_NETWORK_ISOLATED", "1")
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "other"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    with pytest.raises(ValueError):
        member.worker_daemon(tmp_path)


def test_missing_packaged_tools_cannot_fall_back_to_personal_installations(member, monkeypatch, tmp_path):
    monkeypatch.delenv("MOBE_PRODUCT_PACKAGES", raising=False)
    with pytest.raises(member.Unavailable):
        with member.model_tools(SimpleNamespace(root=tmp_path, env={})):
            pytest.fail("started without staged tools")


def test_report_only_the_private_model_label_and_actual_post_counts(member):
    model = SimpleNamespace(requests=["/v1/chat/completions", "/v1/chat/completions"])
    assert member.usage(model) == {"model": member.ScriptedModel.name, "requests": 2}
    model.requests.clear()
    assert member.usage(model)["requests"] == 0


@pytest.mark.parametrize("setting", ["HOME", "MOBE_HOME", "HARNESS_STATE_DIR", "MOBE_NETWORK_ISOLATED"])
def test_worker_uses_only_the_browser_home(member, monkeypatch, tmp_path, setting):
    root = tmp_path.resolve()
    for key, value in {
        "HOME": root / "user", "MOBE_HOME": root / "home", "HARNESS_STATE_DIR": root / "state",
        "MOBE_NETWORK_ISOLATED": "1",
    }.items():
        monkeypatch.setenv(key, str(value))
    daemon = member.worker_daemon(root)
    assert "MOBE_OWNER" not in daemon.env and "MOBE_USER_ID" not in daemon.env
    assert daemon.env["MOBE_DAEMON_AUTOSTART"] == "0"
    monkeypatch.setenv(setting, "other")
    with pytest.raises(ValueError):
        member.worker_daemon(root)


def test_unavailable_tool_does_not_open_a_provider(member, monkeypatch, tmp_path):
    monkeypatch.setattr(member, "_resolve_staged_pi", lambda env: tmp_path / "pi")
    monkeypatch.setattr(member, "_resolve_node_runtime", lambda env, pi: tmp_path / "node")
    monkeypatch.setattr(member, "_resolve_isolated_magpie", lambda env: tmp_path / "magpie")
    monkeypatch.setattr(member, "WorkingModel", lambda: pytest.fail("provider opened before hc"))
    monkeypatch.delenv("MOBE_E2E_HC", raising=False)
    monkeypatch.setenv("MOBE_PRODUCT_PACKAGES", str(tmp_path))
    with pytest.raises(member.Unavailable):
        with member.model_tools(SimpleNamespace(root=tmp_path, env={})):
            pytest.fail("started without staged hc")
