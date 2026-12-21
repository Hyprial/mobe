"""Every owner-key command runs from an Agent session and reaches the daemon (#1637)."""

from __future__ import annotations

import json

import pytest

from mobe.cli.commands.common.services import get_services
from mobe.kernel import ipc_errors

from .conftest import KEY_ID, SENTINEL, WORKER_ENV, FakeDaemon, invoke

COMMANDS = [
    (["provider", "login", "openai", "--stdin"], "user.provider.login"),
    (["provider", "list"], "user.provider.list"),
    (["provider", "logout", "openai", "--key-id", KEY_ID, "--yes"], "user.provider.logout"),
]


@pytest.mark.parametrize("variable", WORKER_ENV)
@pytest.mark.parametrize("command,method", COMMANDS, ids=["login", "list", "logout"])
def test_an_agent_session_reaches_the_daemon(
    monkeypatch: pytest.MonkeyPatch, daemon: FakeDaemon, command: list[str], method: str, variable: str,
) -> None:
    monkeypatch.setenv(variable, "mobe://synthetic/worker")
    daemon.answers[method] = get_services().CliError(ipc_errors.SERVICE_UNAVAILABLE, "synthetic refusal")

    result = invoke([*command, "--json"], stdin=SENTINEL)

    assert daemon.methods() == [method], result.output
    assert not {"actor", "sessionRef", "onBehalfOf"} & set(daemon.calls[0][1])
    assert json.loads(result.stdout)["code"] == ipc_errors.SERVICE_UNAVAILABLE
    assert SENTINEL not in result.output


@pytest.mark.parametrize("variable", WORKER_ENV)
def test_an_agent_session_starts_a_subscription_login(
    monkeypatch: pytest.MonkeyPatch, daemon: FakeDaemon, variable: str,
) -> None:
    from mobe.cli.commands.provider import commands as provider_commands

    monkeypatch.setenv(variable, "mobe://synthetic/worker")
    started: list[str] = []
    monkeypatch.setattr(
        provider_commands.signin, "run_subscription_login",
        lambda _services, provider, *, json_output: started.append(provider) or {"ok": True},
    )

    invoke(["provider", "login", "codex", "--subscription", "--json"])

    assert started == ["codex"]
