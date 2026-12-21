"""Agent commands run from an Agent session and reach the daemon (#1637)."""

import json

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app
import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common.services import get_services
from mobe.kernel import ipc_errors

WORKER_ENV = ("MOBE_WORKER_ACTOR", "MOBE_WORKER_SESSION_REF", "MOBE_MANAGED_WORKER")
COMMANDS = (
    (["agent", "model", "configure", "worker", "--model", "m", "--harness", "jev",
      "--binding-revision", "0", "--cell-revision", "1", "--operation-id", "op-1", "--json"], "agent.model.configure"),
    (["agent", "destroy", "worker", "--yes", "--json"], "agent.destroy.preview"),
    (["agent", "reset", "worker", "--yes", "--json"], "agent.reset.preview"),
)


@pytest.mark.parametrize("variable", WORKER_ENV)
@pytest.mark.parametrize("command,method", COMMANDS, ids=["configure", "destroy", "reset"])
def test_an_agent_session_reaches_the_daemon(monkeypatch, variable, command, method):
    for name in WORKER_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, "synthetic-worker")
    sent = []

    def request(called, params, **_kwargs):
        sent.append((called, params))
        raise get_services().CliError(ipc_errors.AGENT_NOT_FOUND, "no such agent")

    monkeypatch.setattr(support, "_daemon_request", request)
    result = CliRunner().invoke(app, command)
    assert [called for called, _ in sent] == [method], result.output
    assert not {"actor", "sessionRef", "onBehalfOf"} & set(sent[0][1])
    assert json.loads(result.stdout)["code"] == ipc_errors.AGENT_NOT_FOUND
