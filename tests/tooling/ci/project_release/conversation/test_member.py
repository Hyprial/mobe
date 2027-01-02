"""A conversation reply must be grounded in the real worker read and its own session."""
from __future__ import annotations

import importlib
import io
import json
import subprocess
from contextlib import nullcontext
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


@pytest.fixture
def deferred_body(exchange, monkeypatch, member):
    reply, read, receipt, calls = exchange
    read.update(body=None, bodyBytes=8, conversationId="thread")
    body = {
        "ok": True, "messageId": "q", "message": "question", "from": "owner", "to": "actor",
        "conversationId": "thread", "bodyBytes": 8, "fetched": True, "pending": True,
    }

    def run(worker, *args, **kwargs):
        calls.append((worker.env, args))
        return 0, "", "", body if args[1] == "read" else receipt

    monkeypatch.setattr(member, "run_cli", run)
    return reply, body, calls


def test_deferred_question_is_recovered_by_the_recipient_before_reply(deferred_body):
    reply, _, calls = deferred_body
    assert reply() == {"id": "r", "original": "q", "ack": True}
    assert calls[0] == (
        {"PATH": "tools", "MOBE_WORKER_ACTOR": "actor", "MOBE_WORKER_SESSION_REF": "session"},
        ("message", "read", "q", "--from", "actor", "--json"),
    )
    assert len(calls) == 2 and calls[1][1][1] == "reply"


@pytest.mark.parametrize("field,value", [
    ("ok", False), ("messageId", "other"), ("conversationId", "elsewhere"), ("message", "wrong"),
    ("to", "other"), ("from", "other"), ("bodyBytes", 9), ("fetched", False), ("pending", False),
])
def test_deferred_body_must_still_belong_to_the_incoming_question(deferred_body, field, value):
    reply, body, calls = deferred_body
    body[field] = value
    with pytest.raises(AssertionError):
        reply()
    assert [args[1] for _, args in calls] == ["read"]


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


@pytest.fixture
def controlled_session(member, monkeypatch, tmp_path):
    events = []
    env = dict.fromkeys([
        "PATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
        "MAGPIE_ADDR", "MAGPIE_NO_HANDOVER", "MAGPIE_NO_STATS", "MAGPIE_NO_ACCOUNTS",
    ], "test")
    model = SimpleNamespace(left_alone=set())
    binding = {"harness": "pi", "model": member.ScriptedModel.name}

    def command(*args, **kwargs):
        assert args == ("agent", "stop", "only-mine", "--json")
        events.append("stop")

    daemon = SimpleNamespace(
        root=tmp_path, env=env, command=command, executable=tmp_path / "bin" / "mobe",
        request=lambda *args: {"binding": {"configuration": binding}},
        wait_stopped=lambda **kw: events.append("daemon exited"),
    )
    for resolver in ("_resolve_staged_pi", "_resolve_node_runtime", "_resolve_isolated_hc", "_resolve_isolated_magpie"):
        monkeypatch.setattr(member, resolver, lambda *args: tmp_path / "tool")
    monkeypatch.setattr(member, "_prepare_toolchain_bin", lambda *args: tmp_path)
    monkeypatch.setattr(member, "_controlled_toolchain_path", lambda *args: "test")
    monkeypatch.setattr(member, "_stage_pinned_isolated_hc", lambda *args: None)
    monkeypatch.setattr(member, "_scoped_env_var", lambda *args: nullcontext())
    monkeypatch.setattr(member, "WorkingModel", lambda: nullcontext(model))

    def scripted(*args):
        return nullcontext()

    scripted.name = binding["model"]
    monkeypatch.setattr(member, "ScriptedModel", scripted)
    monkeypatch.setattr(member, "create_worker", lambda *args: "actor")
    monkeypatch.setattr(member, "start_worker", lambda *args: events.append("started") or "session")
    monkeypatch.setattr(member, "end_private_hc", lambda daemon: events.append("hc released"))
    monkeypatch.setattr(member, "emit", lambda **fields: events.append(fields))

    def run(*actions):
        lines = io.StringIO("".join(json.dumps({"action": action}) + "\n" for action in actions))
        monkeypatch.setattr(member.sys, "stdin", lines)
        with member.model_tools(daemon) as active:
            member.serve(daemon, "only-mine", active)

    return run, events, binding, daemon


@pytest.mark.parametrize("field", ["harness", "model"])
def test_mismatched_binding_leaves_control_alive_for_targeted_stop(controlled_session, field):
    run, events, binding, _ = controlled_session
    binding[field] = "wrong"
    run("start", "stop")
    assert events[0]["ready"]
    assert events[1:] == [
        "started", {"failed": True, "action": "start"}, "stop", {"stopped": True}, "daemon exited", "hc released",
    ]


def test_cli_timeout_keeps_cleanup_channel_available(controlled_session, member, monkeypatch):
    run, events, _, _ = controlled_session

    def timeout(*args):
        raise subprocess.TimeoutExpired("message reply", 40)

    monkeypatch.setattr(member, "reply", timeout)
    run("start", "reply", "stop")
    assert events[1:] == [
        "started", {"actor": "actor"}, {"failed": True, "action": "reply"},
        "stop", {"stopped": True}, "daemon exited", "hc released",
    ]


def test_no_hc_cleanup_before_daemon_exit(controlled_session, monkeypatch):
    run, events, _, daemon = controlled_session

    def pending(**kwargs):
        raise TimeoutError("daemon still running")

    monkeypatch.setattr(daemon, "wait_stopped", pending)
    with pytest.raises(TimeoutError, match="daemon still running"):
        run("start", "stop")
    assert "stop" in events
    assert "hc released" not in events


def test_malformed_command_preserves_the_original_error_if_cleanup_also_fails(controlled_session, member, monkeypatch):
    _, events, _, daemon = controlled_session

    def fail(_):
        raise RuntimeError("hc cleanup failed")

    monkeypatch.setattr(member, "end_private_hc", fail)
    monkeypatch.setattr(member.sys, "stdin", io.StringIO("invalid\n"))
    with pytest.raises(json.JSONDecodeError):
        with member.model_tools(daemon) as model:
            member.serve(daemon, "only-mine", model)
    assert events[-1] == "daemon exited"
