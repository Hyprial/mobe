"""cli_claude_interactive: recovery scenarios."""

from __future__ import annotations
from tests.support.runtime.environment import home_with_node_id
import json
from pathlib import Path
from typing import Any
import pytest
from typer.testing import CliRunner

from .support import (
    _initialized_command_home as _initialized_command_home,
)
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
import subprocess as _cli_subprocess
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


@pytest.mark.parametrize(
    "flag",
    [
        "--session-id",
        "--session-id=abc",
        "--resume",
        "--resume=abc",
        "--continue",
        "-c",
        "--fork-session",
    ],
)
@pytest.mark.usefixtures("terminal_agents")
def test_start_claude_interactive_rejects_session_identity_runtime_args(
    monkeypatch: Any, tmp_path: Path, flag: str
) -> None:
    monkeypatch.setenv("MOBE_HOME", str(home_with_node_id(tmp_path / "home")))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("rejected args must never reach the daemon or spawn")

    monkeypatch.setattr(_cli_support, "_daemon_request", forbidden)
    monkeypatch.setattr(_cli_subprocess, "Popen", forbidden)

    result = CliRunner().invoke(
        _cli_root_app,
        [
            "agent",
            "start",
            "claude",
            "--name",
            "worker",
            "--cwd",
            str(tmp_path),
            "--json",
            "--",
            flag,
        ],
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == "INVALID_ARGUMENT"
    assert "--resume <session-id>" in payload["error"]


def test_start_resume_rejected_where_unsupported(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """Unsupported runtimes explain the native reason before daemon access."""

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("rejected args must never reach the daemon")

    monkeypatch.setattr(_cli_support, "_daemon_request", forbidden)

    jev = CliRunner().invoke(
        _cli_root_app,
        [
            "agent",
            "start",
            "jev",
            "--name",
            "worker",
            "--cwd",
            str(tmp_path),
            "--resume",
            "abc",
            "--json",
        ],
    )
    assert jev.exit_code == 1
    assert "no persistent session" in json.loads(jev.stdout)["error"]


def test_start_help_documents_resume_support_and_precise_refusals() -> None:
    import click

    result = CliRunner().invoke(_cli_root_app, ["agent", "start", "--help"])
    assert result.exit_code == 0, result.output
    text = " ".join(click.unstyle(result.output).replace("│", " ").split())
    assert "interactive claude, pi, and codex" in text
    assert "jev has no persistent session" in text


def test_start_claude_headless_remains_daemon_managed(
    monkeypatch: Any, tmp_path: Path
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def daemon_request(
        method: str, params: dict[str, Any] | None = None, *, timeout: float = 15.0
    ) -> dict[str, Any]:
        calls.append((method, params or {}))
        assert timeout > 0
        return {"ok": True, "id": "claude:batch"}

    monkeypatch.setattr(_cli_support, "_daemon_request", daemon_request)
    result = CliRunner().invoke(
        _cli_root_app,
        [
            "agent",
            "start",
            "claude",
            "--name",
            "batch",
            "--cwd",
            str(tmp_path),
            "--headless",
            "--json",
            "--",
            "--model",
            "haiku",
        ],
    )

    assert result.exit_code == 0, result.output
    assert calls == [("agent.start", {"name": "batch", "harness": "claude", "mode": "headless",
                                     "args": ["--model", "haiku"], "cwd": str(tmp_path.resolve())})]
