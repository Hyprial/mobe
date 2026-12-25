"""``mobe agent teleport`` always refuses while teleport is rebuilt (#2717).

An upgraded CLI may talk to a daemon that was not restarted and would still
move the agent, so the command only ever asks for a check (``dryRun``) and
refuses whatever the answer is.  The fake daemon here accepts every request.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as cli_support
from mobe.cli.commands.common.root import app as root_app
from mobe.cli.commands.common.services import get_services
from mobe.error import codes
from mobe.kernel import RequestPortError, ipc_errors
import mobe.cli.runtime.entry  # noqa: F401


@pytest.fixture(params=[True, False], ids=["terminal", "pipe"])
def sent(monkeypatch: pytest.MonkeyPatch, request) -> list[Any]:
    calls: list[Any] = []

    def daemon(method: str, params: Any = None, **_kwargs: Any) -> Any:
        calls.append((method, params))
        node = {"node": "node-b", "uri": "agent://owner-1/node-b/w1"}
        return {"ok": True, "dryRun": params["dryRun"], "agent": "w1", "from": node, "to": node, "bytes": 1, "routines": []}

    monkeypatch.setattr(cli_support, "daemon_request", daemon)
    monkeypatch.setattr(get_services(), "_stdin_isatty", lambda: request.param)
    return calls


def _invoke(*arguments: str):  # type: ignore[no-untyped-def]
    return CliRunner().invoke(root_app, ["agent", "teleport", *arguments], input="y\n", color=False)


CHECK_ONLY = ("teleport.run", {"agent": "w1", "to": "node-b", "dryRun": True})


@pytest.mark.parametrize("options", [[], ["--yes"], ["--dry-run"], ["--dry-run", "--yes"]])
def test_an_older_daemon_that_accepts_is_asked_once_for_a_check_and_the_call_is_refused(sent, options) -> None:
    result = _invoke("w1", "--to", "node-b", *options)
    assert (result.exit_code, result.stdout, sent) == (1, "", [CHECK_ONLY])
    assert "stays on this device" in result.stderr
    assert "Continue?" not in result.stderr
    as_json = _invoke("w1", "--to", "node-b", *options, "--json")
    payload = json.loads(as_json.stdout)
    assert (as_json.exit_code, payload["ok"], payload["code"]) == (1, False, "TELEPORT_RUNTIME_UNSUPPORTED")
    assert sent == [CHECK_ONLY] * 2


@pytest.mark.parametrize(("answer", "shown"), [
    (RequestPortError("TELEPORT_RUNTIME_UNSUPPORTED", "refused"), "TELEPORT_RUNTIME_UNSUPPORTED"),
    (RequestPortError(codes.AGENT_NOT_FOUND, "no agent"), "TELEPORT_RUNTIME_UNSUPPORTED"),
    (ipc_errors.IpcTimeoutError("no answer in time"), "TELEPORT_RUNTIME_UNSUPPORTED"),
    (ipc_errors.DaemonDisconnectedError("closed"), "TELEPORT_RUNTIME_UNSUPPORTED"),
    (ipc_errors.DaemonRestoringError("restoring"), "TELEPORT_RUNTIME_UNSUPPORTED"),
    (ipc_errors.DaemonUnavailableError("not running"), codes.DAEMON_UNAVAILABLE),
], ids=lambda value: getattr(value, "code", ""))
def test_only_a_daemon_that_is_not_running_is_named_instead(monkeypatch, answer, shown) -> None:
    def daemon(method: str, params: Any = None, **_kwargs: Any) -> Any:
        raise answer

    monkeypatch.setattr(cli_support, "daemon_request", daemon)
    result = _invoke("w1", "--to", "node-b", "--yes", "--json")
    assert (result.exit_code, json.loads(result.stdout)["code"]) == (1, shown)


def test_help_says_that_it_is_unavailable() -> None:
    result = _invoke("--help")
    assert result.exit_code == 0, result.output
    assert "temporarily unavailable" in result.stdout
    agent_help = CliRunner().invoke(root_app, ["agent", "--help"], color=False)
    assert "teleport" in agent_help.stdout
