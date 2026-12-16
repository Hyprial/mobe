"""The public agent CLI lists teleport."""

from __future__ import annotations

import typer
from typer.testing import CliRunner

from mobe.cli.runtime import entry as cli


def test_agent_group_has_teleport() -> None:
    agent = typer.main.get_command(cli.app).commands["agent"]
    assert "teleport" in agent.commands


def test_agent_help_lists_teleport() -> None:
    result = CliRunner().invoke(cli.app, ["agent", "--help"])
    assert result.exit_code == 0, result.output
    lines = [line.strip("│ ").split(" ", 1)[0] for line in result.output.splitlines()]
    assert "teleport" in lines
