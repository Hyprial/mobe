"""The Agent organization CLI delegates decisions and renders daemon receipts."""

import json

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support
from mobe.cli.commands.common.services import get_services
from mobe.cli.runtime.entry import app


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "mobe"))
    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", lambda: None)


@pytest.mark.parametrize(("command", "method"), [("ls", "list"), ("remove", "remove"), ("add", "add")])
def test_agent_org_commands_use_daemon_and_json(monkeypatch, command, method):
    agent_id = "a." + "a" * 26
    row = {"org": "Team", "spaceId": "e5de378b-5154-46bf-8ba8-28e20775e1e1", "listed": command != "remove"}
    payload = {"agentId": agent_id, "orgs": [row]} if command == "ls" else {"agentId": agent_id, **row, "changed": True}
    tail = [] if command == "ls" else ["Team"]
    calls = []

    def request(method, params):
        calls.append((method, params))
        return payload

    monkeypatch.setattr(support, "_daemon_request", request)
    argv = ["agent", "org", command, "worker", *tail]
    result = CliRunner().invoke(app, [*argv, "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ok": True, **payload}
    assert calls == [(f"agent.org.{method}", {"name": "worker", **({"org": "Team"} if tail else {})})]

    human = CliRunner().invoke(app, argv)
    assert human.exit_code == 0, human.output
    assert "Team" in human.stdout
    if command != "ls":
        assert "saved" in human.stdout.lower()
        assert "sync" in human.stdout.lower()


def test_agent_org_refusal_displays_the_remote_device_id(monkeypatch):
    message = "Agent 'worker' is on device 'other-device'. Run this command on that device."
    data = {"deviceId": "other-device"}

    def request(_method, _params):
        raise get_services().CliError("AGENT_NOT_ON_THIS_DEVICE", message, data)

    monkeypatch.setattr(support, "_daemon_request", request)
    runner = CliRunner()
    argv = ["agent", "org", "remove", "worker", "Team"]
    result = runner.invoke(app, [*argv, "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "ok": False, "code": "AGENT_NOT_ON_THIS_DEVICE", "error": message, "data": data,
    }
    human = runner.invoke(app, argv)
    assert human.exit_code == 1
    assert "on device 'other-device'" in human.stderr
