"""``mobe agent stop`` says that it ended a program and passes the daemon's warnings on (#2951)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)
from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app
from mobe.cli.commands.common.services import get_services

ENDED = {"endedPrograms": ["editor", "helper"]}
WARNED = {"warnings": ["The terminal service could not be checked."]}


@pytest.fixture
def stop(monkeypatch):
    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", lambda: None)

    def run(more: dict[str, Any], *options: str) -> Any:
        answer = {"ok": True, "removed": ["claude:writer"], **more}
        monkeypatch.setattr(support, "_daemon_request", lambda method, params=None, **_: answer)
        result = CliRunner().invoke(app, ["agent", "stop", "writer", *options])
        assert result.exit_code == 0, result.output
        return result

    return run


@pytest.mark.parametrize(("more", "said"), [
    (ENDED, "Ended a program that was still running in its terminal: editor, helper."),
    (WARNED, WARNED["warnings"][0]),
])
def test_a_person_reads_it_on_stderr(stop, more, said) -> None:
    result = stop(more)
    assert result.stderr.strip() == said
    assert "claude:writer" in result.stdout and next(iter(more)) not in result.stdout


@pytest.mark.parametrize("more", [ENDED, WARNED])
def test_json_carries_it_unchanged(stop, more) -> None:
    result = stop(more, "--json")
    assert json.loads(result.stdout) == {"ok": True, "removed": ["claude:writer"], **more}
    assert result.stderr == ""


def test_a_plain_stop_says_nothing_more(stop) -> None:
    assert stop({}).stderr == ""
