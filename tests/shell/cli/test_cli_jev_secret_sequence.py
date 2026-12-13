"""Public CLI ordering and isolation for the Jev secret control plane."""

from __future__ import annotations

from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


def test_configure_jev_and_start_from_its_binding(monkeypatch) -> None:
    calls = []

    def daemon(method, params=None, **kwargs):
        calls.append((method, params))
        if method == "agent.create":
            return {"ok": True, "created": True, "agent": {"name": params["name"]}}
        return {"ok": True}

    monkeypatch.setattr(_cli_support, "_daemon_request", daemon)
    monkeypatch.setattr(_cli_get_services(), "require_initialized_mobe_home", lambda: None)
    runner = CliRunner()
    for args in (
        ["create", "--name", "chooser"], ["model", "status", "chooser"],
        ["model", "configure", "chooser", "--harness", "jev", "--model", "typesafe/jev-latest",
         "--binding-revision", "0", "--cell-revision", "1", "--operation-id", "first"],
        ["start", "jev", "--name", "chooser"],
    ):
        result = runner.invoke(_cli_root_app, ["agent", *args, "--json"])
        assert result.exit_code == 0, result.output
    assert [method for method, _ in calls] == ["agent.create", "agent.model.status", "agent.model.configure", "agent.start"]
    assert calls[2][1]["configuration"] == {"harness": "jev", "mode": "headless", "model": "typesafe/jev-latest"}
    assert "model" not in calls[3][1] and "provider" not in calls[3][1]
