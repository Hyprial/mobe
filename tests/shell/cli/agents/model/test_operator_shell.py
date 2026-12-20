"""Owner-only Agent commands refuse a worker shell before any request (#1582)."""

import json

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app
import mobe.cli.runtime.entry  # noqa: F401

COMMANDS = (
    ["agent", "model", "configure", "worker", "--model", "m", "--harness", "jev",
     "--binding-revision", "0", "--cell-revision", "1", "--operation-id", "op-1", "--json"],
    ["agent", "destroy", "worker", "--yes", "--json"],
    ["agent", "reset", "worker", "--yes", "--json"],
)


@pytest.mark.parametrize("variable", sorted(support.OWNER_KEY_WORKER_ENV))
@pytest.mark.parametrize("command", COMMANDS, ids=lambda command: " ".join(command[:3]))
def test_worker_shell_is_refused_without_contacting_the_daemon(monkeypatch, variable, command):
    for name in support.OWNER_KEY_WORKER_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, "synthetic-worker")

    def no_request(*args, **kwargs):
        pytest.fail("a worker shell must not reach the daemon")

    monkeypatch.setattr(support, "_daemon_request", no_request)
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["code"] == "CALLER_NOT_AUTHORIZED"
