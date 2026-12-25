"""``agent cell show`` and ``agent list`` print that an Agent's rules do not apply (#2982)."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common import support as cli_support
from mobe.cli.commands.common.root import app as root_app

NOTICE = "The allow and deny rules of member worker do not apply: codex does not support them."
UNAPPLIED = {"harness": "codex", "message": NOTICE}


def _answers(noticed: bool) -> dict[str, dict[str, object]]:
    member = {"name": "worker", "role": "harness"}
    listed = [{"member": "worker", **UNAPPLIED}]
    return {
        "agent.cell.get": {
            "ok": True,
            "cell": {"cellId": "c.example", "revision": 7, "members": [], "params": {}},
            "snapshot": {"state": "active", "effectiveRevision": 7, "members": [member]},
            **({"rulesNotApplied": listed} if noticed else {}),
        },
        "agent.list": {
            "ok": True,
            "agents": [{"actor": "worker", "status": "online", **({"rulesNotApplied": listed} if noticed else {})}],
        },
    }


@pytest.mark.parametrize("noticed", [True, False])
@pytest.mark.parametrize("command", [("cell", "show", "worker"), ("list",)], ids=["show", "list"])
def test_the_notice_is_printed_only_when_the_daemon_sends_it(monkeypatch, command, noticed) -> None:
    answers = _answers(noticed)
    monkeypatch.setattr(cli_support, "_daemon_request", lambda method, *_args, **_kwargs: answers[method])
    shown = CliRunner().invoke(root_app, ["agent", *command], color=False)
    assert shown.exit_code == 0, shown.output
    assert " ".join(shown.stdout.split()).count(NOTICE) == (1 if noticed else 0)
    assert "{'member'" not in shown.stdout
    answered = CliRunner().invoke(root_app, ["agent", *command, "--json"])
    assert json.loads(answered.stdout) == answers["agent.cell.get" if command[0] == "cell" else "agent.list"]


@pytest.mark.parametrize("expected", [True, False])
def test_a_save_names_the_restart_it_did_not_cause(monkeypatch, tmp_path, expected) -> None:
    rows = [{"member": "editor", "when": "now", "reason": "rules-not-in-force"}]
    answer = {"ok": True, "cellId": "c.example", "revision": 8, "appliedRevision": 7, "state": "degraded",
              **({"expectedRestarts": rows} if expected else {})}
    monkeypatch.setattr(cli_support, "_daemon_request", lambda *_args, **_kwargs: answer)
    fragment = tmp_path / "cell.json"
    fragment.write_text(json.dumps({"name": "another name"}), encoding="utf-8")
    command = ["agent", "cell", "apply", "worker", "--expected-revision", "7", "--file", str(fragment)]
    shown = CliRunner().invoke(root_app, command, color=False)
    assert shown.exit_code == 0, shown.output
    sentence = (
        "editor: mobe will now try to restart it, because its saved allow and deny rules are not in force "
        "yet. This is not caused by the change you just saved. If the restart does not work, the rules are "
        "still not in force; the next save tries again."
    )
    assert " ".join(shown.stdout.split()).count(sentence) == (1 if expected else 0)
    assert json.loads(CliRunner().invoke(root_app, [*command, "--json"]).stdout) == answer
