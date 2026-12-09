"""``mobe org invite`` prints the long invite link only, with no short-link output."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.runtime import entry as cli
from tests.shell.cli.org.test_cli_org import _invite_result, _org_ipc_env

_REPO = Path(__file__).resolve().parents[3]
_COMMANDS = _REPO / "src" / "mobe" / "cli" / "commands" / "org" / "member" / "commands.py"


def _invoke(monkeypatch, tmp_path: Path, *extra: str):
    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setattr(_cli_support, "_daemon_request", lambda *_a, **_k: dict(_invite_result()))
    return CliRunner().invoke(cli.app, ["org", "invite", "group-acme", *extra])


def test_org_invite_command_references_no_short_link_module_or_reason() -> None:
    source = _COMMANDS.read_text(encoding="utf-8")

    assert "invites.shortlink" not in source
    assert "shortLinkReason" not in source
    assert "short_link_unavailable" not in source


def test_org_invite_json_has_no_short_link_fields_or_stderr(
    monkeypatch, tmp_path: Path
) -> None:
    result = _invoke(monkeypatch, tmp_path, "--json")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["link"] == _invite_result()["link"]
    assert payload["link"].startswith("mobe://join#v3.")
    assert "user" not in payload
    assert "member" not in payload
    assert "aclMember" not in payload
    assert "short" not in payload
    assert "shortLinkReason" not in payload
    assert (result.stderr or "") == ""


def test_org_invite_human_prints_long_link_and_secret_notice(
    monkeypatch, tmp_path: Path
) -> None:
    result = _invoke(monkeypatch, tmp_path)

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith(str(_invite_result()["link"]) + "\n")
    assert "长链：" not in result.stdout
    assert "私发，勿贴群" in result.stdout
    assert (result.stderr or "") == ""
