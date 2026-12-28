"""The operator sends approval material only through stdin and private IPC."""

import json

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support
from mobe.cli.commands.common.services import get_services
from mobe.cli.runtime.entry import app

VERSION = "1" * 32
SECRET = "proof-value-" + "x" * 76
APPROVAL = {"version": VERSION, "confirm": True, "operation": "open",
            "signature": SECRET, "approval": "a" * 64}
HOST = {"subject": "alpha", "host": "verified", "context": "work", "execution": "job",
        "authorization": "one", "protocol": "mobe.external.v1", "capabilities": ["route"]}


@pytest.fixture
def calls(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "app"))
    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", lambda: None)
    actions = []

    def request(method, params, **kwargs):
        actions.append((method, params))
        if method == "agent.start":
            return {"ok": True, "accepted": True, "mode": "interactive", "running": False}
        return {"ok": True, "state": "offline", "operation": "open", "version": VERSION}

    monkeypatch.setattr(support, "_daemon_request", request)
    return actions


def invoke(args, payload=None, *, structured=True):
    return CliRunner().invoke(app, ["agent", *args] + (["--json"] if structured else []),
                              input=payload if isinstance(payload, str) else json.dumps(payload))


def answer(args, payload=None):
    result = invoke(args, payload)
    assert result.exit_code == 0, result.output
    assert SECRET not in result.output
    return json.loads(result.stdout)


def test_setup_queries_and_release_are_operator_actions(calls):
    answer(["connector", "prepare", "assistant", "--operation", "open"], HOST)
    answer(["connector", "prepare", "assistant", "--operation", "move", "--binding-version", VERSION], HOST)
    answer(["connector", "status", "assistant", "--operation", "open"])
    answer(["connector", "release", "assistant", "--binding-version", VERSION, "--operation", "release"])
    assert calls == [
        ("agent.connector.prepare", {"name": "assistant", "operation": "open", "host": HOST}),
        ("agent.connector.prepare", {"name": "assistant", "version": VERSION, "operation": "move", "host": HOST}),
        ("agent.connector.status", {"name": "assistant", "operation": "open"}),
        ("agent.connector.release", {"name": "assistant", "version": VERSION, "operation": "release"}),
    ]


@pytest.mark.parametrize("proof", [APPROVAL, {"resume": True, "version": VERSION}])
def test_start_does_not_attach_a_viewer_or_add_native_options(calls, proof):
    data = answer(["start", "external", "--name", "assistant", "--connector-stdin"], proof)
    assert data["accepted"] and not data["running"] and "online" not in data
    assert calls == [("agent.start", {"name": "assistant", "mode": "interactive",
                                     "harness": "external", "connector": proof})]


def test_return_to_native_requires_a_saved_model_revision(calls):
    request = {"replace": True, "bindingRevision": 4, "version": VERSION, "operation": "transfer"}
    answer(["start", "pi", "--name", "assistant", "--model", "team/work", "--connector-stdin"], request)
    assert calls == [("agent.start", {"name": "assistant", "mode": "interactive", "model": "team/work",
                                     "harness": "pi", "connector": request})]


@pytest.mark.parametrize("args", [
    ["external"], ["external", "--connector-stdin", "--model", "not-used"],
    ["external", "--connector-stdin", "--member", "other"], ["external", "--connector-stdin", "--headless"],
    ["external", "--connector-stdin", "--provider", "not-used"], ["external", "--connector-stdin", "--resume", "old"],
    ["external", "--connector-stdin", "--other"], ["external", "--connector-stdin", "--tier", "fast"],
    ["claude", "--connector-stdin"], ["unknown", "--connector-stdin", "--model", "fake"],
])
def test_ambiguous_execution_is_rejected_before_dispatch(calls, args):
    result = invoke(["start", "--name", "assistant", *args], APPROVAL)
    assert result.exit_code != 0 and not calls and SECRET not in result.output
    assert json.loads(result.stdout)["ok"] is False


@pytest.mark.parametrize("payload", [SECRET, SECRET * 200, "[]", "{}", '{"confirm":false,"confirm":true}'])
def test_invalid_input_does_not_echo_or_submit(calls, payload):
    result = invoke(["start", "external", "--name", "assistant", "--connector-stdin"], payload)
    assert not calls and result.exit_code != 0
    assert SECRET not in result.output and json.loads(result.stdout)["ok"] is False


def test_operator_can_distinguish_identically_named_organizations(calls, monkeypatch):
    def review(method, params, **kwargs):
        assert method == "agent.connector.prepare"
        return {
            "account": "user", "device": "device", "member": "member", "agent": "assistant",
            "host": "known", "fingerprint": "f" * 64, "subject": "bot", "context": "root",
            "authorization": "one", "scope": ["send"], "stopsMember": True, "legacy": False,
            "attempts": {"accepted": 7, "uncertain": 2}, "challenge": SECRET, "approval": "private-offer",
            "orgs": [{"org": "studio", "spaceId": "space-first", "listed": True},
                     {"org": "studio", "spaceId": "space-other", "listed": False}],
        }

    monkeypatch.setattr(support, "_daemon_request", review)
    result = invoke(["connector", "prepare", "assistant", "--operation", "open"], HOST, structured=False)
    assert result.exit_code == 0, result.output
    assert "studio" in result.output and "space-first" in result.output and "space-other" not in result.output
    assert "accepted 7" in result.output and "uncertain 2" in result.output
    assert "will stop" in result.output and "preserves" in result.output
    assert SECRET not in result.output and "private-offer" not in result.output
