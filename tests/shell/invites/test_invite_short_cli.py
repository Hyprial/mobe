"""org invite short-link presentation: the CLI renders what the daemon answered.

Decisions recorded here instead of inline:

* Step 5 L1 (t1rd 2026-12-08, B1): the daemon's ``org.invite`` answer carries
  ``short`` and ``shortLinkReason``; the CLI never shortens a link itself.
  These cases fake the daemon answer and check only the presentation: the
  short link first with the long link below it, the long link alone when the
  short one is missing, and the reason code on stderr (t257 ruling 1: every
  non-null reason, ``SHORT_LINK_NOT_LOGGED_IN`` included).
"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.runtime import entry as cli
from tests.shell.cli.org.test_cli_org import _invite_result, _org_ipc_env

SHORT = "https://short.example.test/s/abc"


def _answer(short: str | None, reason: str | None) -> dict[str, object]:
    return {**_invite_result(), "short": short, "shortLinkReason": reason}


def _run(monkeypatch, tmp_path: Path, answer: dict[str, object], *extra: str):
    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setattr(_cli_support, "_daemon_request", lambda *_a, **_k: dict(answer))
    return CliRunner().invoke(cli.app, ["org", "invite", "group-acme", "--user", "bob", *extra])


def test_org_invite_short_link_is_primary_and_long_link_stays(
    monkeypatch, tmp_path: Path
) -> None:
    result = _run(monkeypatch, tmp_path, _answer(SHORT, None), "--json")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["short"] == SHORT
    assert payload["shortLinkReason"] is None
    assert payload["link"] == _invite_result()["link"]
    assert "secretpayload" not in (result.stderr or "")


def test_org_invite_short_link_failure_keeps_the_long_link(
    monkeypatch, tmp_path: Path
) -> None:
    result = _run(monkeypatch, tmp_path, _answer(None, "SHORT_LINK_UNREACHABLE"), "--json")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["short"] is None
    assert payload["link"] == _invite_result()["link"]
    assert "SHORT_LINK_UNREACHABLE" in (result.stderr or "")


def test_org_invite_human_output_marks_short_and_secret(
    monkeypatch, tmp_path: Path
) -> None:
    result = _run(monkeypatch, tmp_path, _answer(SHORT, None))

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith(SHORT + "\n")
    assert f"长链：{_invite_result()['link']}" in result.stdout
    assert "私发，勿贴群" in result.stdout


def test_org_invite_human_output_without_short_puts_the_long_link_first(
    monkeypatch, tmp_path: Path
) -> None:
    result = _run(monkeypatch, tmp_path, _answer(None, "SHORT_LINK_TIMEOUT"))

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith(str(_invite_result()["link"]) + "\n")
    assert "长链：" not in result.stdout
    assert "SHORT_LINK_TIMEOUT" in (result.stderr or "")


def test_org_invite_unlogged_short_link_is_reported(monkeypatch, tmp_path: Path) -> None:
    result = _run(monkeypatch, tmp_path, _answer(None, "SHORT_LINK_NOT_LOGGED_IN"), "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["short"] is None
    assert "SHORT_LINK_NOT_LOGGED_IN" in (result.stderr or "")
