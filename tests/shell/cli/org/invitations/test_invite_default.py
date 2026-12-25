"""``mobe org invite`` always asks for a verified invitation and explains a refusal."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.runtime import entry as cli
from tests.shell.cli.org.test_cli_org import _invite_result, _org_ipc_env


def _invoke(monkeypatch, tmp_path: Path, answer, *argv: str):
    _org_ipc_env(monkeypatch, tmp_path)
    sent: list[object] = []

    def request(method, params=None, **_kwargs):
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        sent.append((method, params))
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    return CliRunner().invoke(cli.app, ["org", *argv]), sent


@pytest.mark.parametrize("argv", [
    ("invite", "group-acme"), ("invite", "group-acme", "--verify-account"), ("group", "invite", "group-acme"),
])
def test_every_spelling_requests_a_verified_invitation(monkeypatch, tmp_path, argv) -> None:
    result, sent = _invoke(monkeypatch, tmp_path, _invite_result(), *argv)

    assert result.exit_code == 0, result.output
    assert sent == [("org.invite", {"org": "group-acme", "verifyAccount": True})]
    assert "对方需要 mobe 0.5.7 或更新版本" in result.stdout


@pytest.mark.parametrize(("code", "data", "expected"), [
    ("IDENTITY_UNBOUND", None, "Sign in with 'mobe login'"),
    ("RATE_LIMITED", {"retryAfterMs": 61_000}, "Wait about 2 minute(s)"),
    ("RATE_LIMITED", None, "Wait a while"),
    ("ACCOUNT_REQUIRED", None, "Sign in with 'mobe login'"),
    ("SERVICE_UNAVAILABLE", {"phase": "mailbox", "reason": "unreachable"}, "Check the network connection"),
    ("SERVICE_UNAVAILABLE", {"phase": "mailbox", "reason": "refused"}, "run 'mobe doctor'"),
    ("SERVICE_UNAVAILABLE", {"phase": "local-state", "reason": "unavailable"}, "daemon text"),
    ("ORG_MAILBOX_LIMIT_REACHED", None, "daemon text Then run the command again."),
    ("ORG_ACTION_NOT_AUTHORIZED", None, "daemon text"),
])
def test_a_refusal_says_no_link_exists_and_never_falls_back(monkeypatch, tmp_path, code, data, expected) -> None:
    refusal = _cli_support.CliError(code, "daemon text", data)

    result, sent = _invoke(monkeypatch, tmp_path, refusal, "invite", "group-acme", "--json")

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == code
    assert payload["error"].startswith("No invitation was created")
    assert expected in payload["error"]
    assert len(sent) == 1


def test_an_open_outcome_keeps_the_daemon_text(monkeypatch, tmp_path) -> None:
    refusal = _cli_support.CliError("ORG_ACTOR_TIMEOUT", "daemon text", {"timeoutSeconds": 10})

    result, _ = _invoke(monkeypatch, tmp_path, refusal, "invite", "group-acme", "--json")

    assert json.loads(result.stdout)["error"] == "daemon text"


def test_a_home_without_an_account_is_told_to_sign_in(monkeypatch, tmp_path) -> None:
    _org_ipc_env(monkeypatch, tmp_path)

    def request(method, params=None, **_kwargs):
        assert method == "org.resolve"
        raise _cli_support.CliError("ACCOUNT_REQUIRED", "this daemon has no account yet; sign in first")

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    result = CliRunner().invoke(cli.app, ["org", "invite", "group-acme", "--json"])

    assert json.loads(result.stdout)["error"].startswith("No invitation was created. Sign in")


@pytest.mark.parametrize("command", ["invite", "network"])
def test_the_notices_of_the_daemon_are_shown_beside_the_answer(monkeypatch, tmp_path, command) -> None:
    answer = _invite_result() if command == "invite" else {"orgs": ["group-acme"], "directory": {}, "sources": {}}
    answer["notices"] = ["设备 x 已被移除，请再邀请一次。"]

    result, _ = _invoke(monkeypatch, tmp_path, answer, command, "group-acme")

    assert result.exit_code == 0, result.output
    assert result.stderr.count(answer["notices"][0]) == 1
    assert answer["notices"][0] not in result.stdout

    result, _ = _invoke(monkeypatch, tmp_path, answer, command, "group-acme", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["notices"] == answer["notices"]
