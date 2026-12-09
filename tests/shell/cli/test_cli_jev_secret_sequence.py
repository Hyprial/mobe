"""Jev CLI creates a logical binding and starts an existing member by name."""

from typer.testing import CliRunner

from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app
from mobe.cli.commands.common.services import get_services
import mobe.cli.runtime.entry  # noqa: F401


def test_jev_cli_passes_creation_model_and_omits_selection_on_restart(monkeypatch):
    calls = []

    def daemon(method, params, **kwargs):
        calls.append((method, params))
        return {"ok": True, "accepted": True, "running": True}

    monkeypatch.setattr(support, "_daemon_request", daemon)
    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", lambda: None)
    runner = CliRunner()
    args = ["agent", "start", "jev", "--name", "decider", "--json"]
    result = runner.invoke(app, [*args, "--model", "typesafe-2/jev-preview"])
    assert result.exit_code == 0, result.output
    assert runner.invoke(app, args).exit_code == 0
    first, second = calls
    assert first[0] == second[0] == "agent.start"
    assert first[1]["modelConfiguration"] == {
        "harness": "jev", "mode": "headless", "model": "typesafe-2/jev-preview",
    }
    assert "model" not in first[1] and "modelConfiguration" not in second[1]


def test_secret_cli_refusal_performs_zero_writes(monkeypatch):
    calls = []
    monkeypatch.setattr(support, "_daemon_request", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", lambda: None)
    result = CliRunner().invoke(
        app, ["agent", "secret", "provider-write", "typesafe", "--field", "key", "--json"], input="\n",
    )
    assert result.exit_code != 0
    assert calls == []
