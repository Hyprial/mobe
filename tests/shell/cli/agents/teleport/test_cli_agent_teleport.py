"""``mobe agent teleport`` refuses by itself while teleport is rebuilt (#2717).

An upgraded CLI may talk to a daemon that was not restarted and would still
move the agent, so the command sends nothing.  The fake daemon here would
accept every request.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as cli_support
from mobe.cli.commands.common.root import app as root_app
from mobe.cli.commands.common.services import get_services
import mobe.cli.runtime.entry  # noqa: F401


@pytest.fixture(params=[True, False], ids=["terminal", "pipe"])
def sent(monkeypatch: pytest.MonkeyPatch, request) -> list[Any]:
    calls: list[Any] = []

    def daemon(method: str, params: Any = None, **_kwargs: Any) -> Any:
        calls.append((method, params))
        node = {"node": "node-b", "uri": "agent://owner-1/node-b/w1"}
        return {"ok": True, "dryRun": False, "agent": "w1", "from": node, "to": node, "bytes": 1, "routines": []}

    monkeypatch.setattr(cli_support, "daemon_request", daemon)
    monkeypatch.setattr(get_services(), "_stdin_isatty", lambda: request.param)
    return calls


def _invoke(*arguments: str):  # type: ignore[no-untyped-def]
    return CliRunner().invoke(root_app, ["agent", "teleport", *arguments], input="y\n", color=False)


@pytest.mark.parametrize("options", [[], ["--yes"], ["--dry-run"], ["--dry-run", "--yes"]])
def test_every_call_is_refused_without_a_question_or_a_request(sent, options) -> None:
    result = _invoke("w1", "--to", "node-b", *options)
    assert (result.exit_code, result.stdout, sent) == (1, "", [])
    assert "stays on this device" in result.stderr
    assert "Continue?" not in result.stderr
    as_json = _invoke("w1", "--to", "node-b", *options, "--json")
    payload = json.loads(as_json.stdout)
    assert (as_json.exit_code, payload["ok"], payload["code"]) == (1, False, "TELEPORT_RUNTIME_UNSUPPORTED")
    assert sent == []


def test_help_says_that_it_is_unavailable() -> None:
    result = _invoke("--help")
    assert result.exit_code == 0, result.output
    assert "temporarily unavailable" in result.stdout
    agent_help = CliRunner().invoke(root_app, ["agent", "--help"], color=False)
    assert "teleport" in agent_help.stdout
