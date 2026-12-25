"""The daemon's start warnings reach a person once, in text and in JSON (#2874)."""

import json

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app
from mobe.cli.commands.common.services import get_services

NOTICE = "new messages do not wake it by themselves"

pytestmark = pytest.mark.usefixtures("terminal_agents")


def _start(monkeypatch, *options):
    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", lambda: None)
    monkeypatch.setattr(support, "worker_session_binding", lambda: None)
    monkeypatch.setattr(
        support, "_daemon_request",
        lambda method, params, **kwargs: {"ok": True, "running": True, "warnings": [NOTICE]},
    )
    result = CliRunner().invoke(app, ["agent", "start", "claude", "--name", "worker", *options])
    assert result.exit_code == 0, result.output
    return result


def test_text_output_shows_the_notice_once(monkeypatch):
    result = _start(monkeypatch)
    assert result.stderr.count(NOTICE) == 1
    assert NOTICE not in result.stdout


def test_json_output_carries_the_notice_once(monkeypatch):
    result = _start(monkeypatch, "--json")
    assert json.loads(result.stdout)["warnings"] == [NOTICE]
    assert (result.stdout + result.stderr).count(NOTICE) == 1
