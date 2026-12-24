"""Main Agent in the CLI (#1519, journey rows A1 and E5b, gaps G11 and G12).

``mobe agent list --main`` selects the row the daemon marks ``main: true``;
the human list labels it 「主 Agent」.  ``mobe agent reset`` previews what
is cleared and kept, confirms on stderr and executes by ``operationId``.
``mobe agent destroy`` on the main Agent renders the daemon's
``MAIN_AGENT_UNDELETABLE`` with the stop/reset hint, and ``mobe agent teleport`` renders
``MAIN_AGENT_NOT_MOVABLE`` as one main Agent per device.  The daemon decides
every outcome; these tests drive a fake daemon.
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.error import codes
from mobe.kernel import RequestPortError
from mobe.cli.commands.common import support as cli_support
from mobe.cli.commands.common.root import app as root_app
from mobe.core.edge.api.request_catalog.agent.reset.specs import CLEARED, KEPT
from mobe.cli.output.status import render_agent_reset, render_reset_preview
import mobe.cli.runtime.entry  # noqa: F401

CLEARS = list(CLEARED)
KEEPS = list(KEPT)
ACTOR = "agent:op:node-1:mobe"


def _row(actor: str, *, main: bool | None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "uri": f"agent:op:node-1:{actor}",
        "actor": actor,
        "owner": "op",
        "machine": "node-1",
        "status": "offline",
        "agentId": None,
        "displayName": actor,
    }
    if main is not None:
        row["main"] = main
    return row


class _Daemon:
    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, Any]] = []

    def __call__(self, method: str, params: Any = None, **_kwargs: Any) -> Any:
        self.calls.append((method, params))
        answer = self.answers[method]
        if isinstance(answer, Exception):
            raise answer
        return deepcopy(answer)


def _install(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> _Daemon:
    daemon = _Daemon(answers)
    monkeypatch.setattr(cli_support, "_daemon_request", daemon)
    monkeypatch.setattr(cli_support, "daemon_request", daemon)
    return daemon


def _invoke(*arguments: str, stdin: str | None = None):  # type: ignore[no-untyped-def]
    return CliRunner().invoke(root_app, ["agent", *arguments], input=stdin, color=False)


def _listing(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "agents": list(rows), "agentsWithoutRoutine": []}


def test_list_main_json_keeps_the_envelope_with_only_the_main_row(monkeypatch) -> None:
    daemon = _install(monkeypatch, {"agent.list": _listing(
        _row("worker", main=False), _row("mobe", main=True),
    )})
    result = _invoke("list", "--main", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == _listing(_row("mobe", main=True))
    assert daemon.calls == [("agent.list", {})]


def test_list_main_human_shows_only_the_main_agent(monkeypatch) -> None:
    _install(monkeypatch, {"agent.list": _listing(
        _row("worker", main=False), _row("mobe", main=True),
    )})
    result = _invoke("list", "--main")
    assert result.exit_code == 0, result.output
    assert "主 Agent" in result.output
    assert "worker" not in result.output


@pytest.mark.parametrize("rows", [
    (_row("worker", main=False),),
    (_row("legacy", main=None),),
    (),
])
def test_list_main_without_a_main_row_is_a_clear_refusal(monkeypatch, rows) -> None:
    _install(monkeypatch, {"agent.list": _listing(*rows)})
    result = _invoke("list", "--main", "--json")
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == codes.AGENT_NOT_FOUND
    assert payload["data"]["agents"] == [row["actor"] for row in rows]
    human = _invoke("list", "--main")
    assert human.exit_code == 1
    assert "主 Agent" in human.output


@pytest.mark.parametrize("extra", [["--exclude-wf"], ["--inactive-since", "2h"]])
def test_list_main_refuses_filters_before_asking_the_daemon(monkeypatch, extra) -> None:
    daemon = _install(monkeypatch, {"agent.list": _listing(_row("mobe", main=True))})
    result = _invoke("list", "--main", *extra, "--json")
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["code"] == codes.INVALID_ARGUMENT
    assert daemon.calls == []


def test_human_list_labels_the_main_agent_only(monkeypatch) -> None:
    _install(monkeypatch, {"agent.list": _listing(
        _row("worker", main=False), _row("mobe", main=True),
    )})
    result = _invoke("list")
    assert result.exit_code == 0, result.output
    assert result.output.count("主 Agent") == 1
    marked = [line for line in result.output.splitlines() if "主 Agent" in line]
    assert "mobe" in marked[0]


def _reset_answers(running: bool = True) -> dict[str, Any]:
    return {
        "agent.reset.preview": {
            "ok": True, "actor": ACTOR, "agent": "mobe", "main": True,
            "operationId": "op-reset-1", "expiresAt": 4102444800000,
            "summary": "Stop this Agent and clear its harness settings.",
            "running": running, "clears": CLEARS, "keeps": KEEPS,
        },
        "agent.reset": {
            "ok": True, "reset": True, "actor": ACTOR, "agent": "mobe", "main": True,
            "stopped": [ACTOR] if running else [], "cleared": CLEARS, "kept": KEEPS,
        },
    }


def test_reset_yes_previews_then_executes_by_operation_id(monkeypatch) -> None:
    daemon = _install(monkeypatch, _reset_answers())
    result = _invoke("reset", "mobe", "--yes", "--json")
    assert result.exit_code == 0, result.output
    assert daemon.calls == [
        ("agent.reset.preview", {"name": "mobe"}),
        ("agent.reset", {"operationId": "op-reset-1"}),
    ]
    assert json.loads(result.stdout) == _reset_answers()["agent.reset"]


def _named(display: str | None, *, main: bool) -> dict[str, Any]:
    answers = _reset_answers()
    kept = [item for item in KEEPS if main or item != "main"]
    answers["agent.reset.preview"].update(displayName=display, main=main, keeps=kept)
    answers["agent.reset"].update(displayName=display, main=main, kept=kept)
    return answers


def test_reset_text_names_every_contract_item_in_words(monkeypatch) -> None:
    _install(monkeypatch, _named("My-Mobe", main=True))
    result = _invoke("reset", "mobe", "--yes")
    assert result.exit_code == 0, result.output
    for text in (render_reset_preview(_named("My-Mobe", main=True)["agent.reset.preview"]), result.stdout):
        for wire in ("lastSessionId", "runtimeCapabilities", "modelBindings", "launchSpecs", "displayName"):
            assert wire not in text
        assert "上次的会话" in text and "上次启动的运行信息" in text


@pytest.mark.parametrize(("display", "shown"), [("My-Mobe", "My-Mobe"), (None, "mobe")])
def test_reset_text_shows_the_display_name(display: str | None, shown: str) -> None:
    answers = _named(display, main=True)
    assert render_reset_preview(answers["agent.reset.preview"]).splitlines()[0] == f"重置 {shown}（主 Agent）"
    assert render_agent_reset(answers["agent.reset"]).splitlines()[0] == f"已重置 {shown}，现在没有 harness"


def test_reset_text_leads_with_custom_rules_and_names_extra_members() -> None:
    answers = _named("helper", main=False)
    preview, result = answers["agent.reset.preview"], answers["agent.reset"]
    for data in (preview, result):
        data["removedMembers"] = ["worker-codex", "worker-pi"]
    for text, cleared in ((render_reset_preview(preview), "  清除："), (render_agent_reset(result), "  已清除：")):
        assert f"{cleared}自定义工具权限规则（禁止）、自定义工具权限规则（允许）、harness、" in text
        assert "附加 harness 成员：worker-codex、worker-pi" in text
        assert "重新选 harness 后使用默认的工具权限规则，自定义规则需要重新设置" in text


@pytest.mark.parametrize(("custom", "note"), [
    (["customDeny", "customAllow"], "重置后主 Agent 没有任何禁止规则，自定义规则需要重新设置。"),
    (["customDeny"], "重置后主 Agent 没有任何禁止规则，自定义规则需要重新设置。"),
    (["customAllow"], "重新选 harness 后，自定义规则需要重新设置。"),
])
def test_reset_text_never_promises_default_rules_to_the_main_agent(custom: list[str], note: str) -> None:
    answers = _named("helper", main=True)
    items = [*custom, "harness"]
    answers["agent.reset.preview"].update(clears=items)
    answers["agent.reset"].update(cleared=items)
    for text in (render_reset_preview(answers["agent.reset.preview"]), render_agent_reset(answers["agent.reset"])):
        assert f"  注意：{note}" in text.splitlines()
        assert "默认的工具权限规则" not in text


def test_reset_text_is_silent_without_custom_rules_or_extra_members() -> None:
    answers = _named("helper", main=False)
    plain = [item for item in CLEARS if not item.startswith("custom")]
    answers["agent.reset.preview"].update(clears=plain, removedMembers=[])
    answers["agent.reset"].update(cleared=plain, removedMembers=[])
    for text in (render_reset_preview(answers["agent.reset.preview"]), render_agent_reset(answers["agent.reset"])):
        assert "工具权限规则" not in text and "附加 harness 成员" not in text


def test_reset_text_mentions_the_main_marker_only_when_the_daemon_keeps_it() -> None:
    for main in (True, False):
        answers = _named("helper", main=main)
        for text in (render_reset_preview(answers["agent.reset.preview"]), render_agent_reset(answers["agent.reset"])):
            assert ("主 Agent 标记" in text) is main


def test_reset_json_without_yes_requires_confirmation(monkeypatch) -> None:
    daemon = _install(monkeypatch, _reset_answers())
    result = _invoke("reset", "mobe", "--json")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["code"] == "CONFIRMATION_REQUIRED"
    assert daemon.calls == []


def test_reset_interactive_confirms_on_stderr_after_showing_the_preview(monkeypatch) -> None:
    daemon = _install(monkeypatch, _reset_answers())
    monkeypatch.setattr(cli_support.get_services(), "_stdin_isatty", lambda: True, raising=False)
    result = _invoke("reset", "mobe", stdin="y\n")
    assert result.exit_code == 0, result.output
    assert [method for method, _ in daemon.calls] == ["agent.reset.preview", "agent.reset"]
    assert "工作目录" in result.stderr
    assert "对话" in result.stderr
    assert "重置" in result.stderr


def test_reset_interactive_decline_does_not_execute(monkeypatch) -> None:
    daemon = _install(monkeypatch, _reset_answers())
    monkeypatch.setattr(cli_support.get_services(), "_stdin_isatty", lambda: True, raising=False)
    result = _invoke("reset", "mobe", stdin="n\n")
    assert result.exit_code == 1
    assert [method for method, _ in daemon.calls] == ["agent.reset.preview"]


@pytest.mark.parametrize("arguments", [(), ("--yes",), ("--yes", "--json")], ids=["asked", "yes", "json"])
def test_reset_stops_when_the_preview_is_stale(monkeypatch, arguments) -> None:
    daemon = _install(monkeypatch, {
        **_reset_answers(), "agent.reset": cli_support.CliError("PREVIEW_STALE", "changed; preview again"),
    })
    monkeypatch.setattr(cli_support.get_services(), "_stdin_isatty", lambda: True, raising=False)
    result = _invoke("reset", "mobe", *arguments, stdin="y\ny\n")
    assert result.exit_code == 1
    assert [method for method, _ in daemon.calls] == ["agent.reset.preview", "agent.reset"]
    message = "预览之后内容有变化，请重新运行命令查看并确认。重置没有完成，Agent 可能已经停止运行。"
    if "--json" in arguments:
        payload = json.loads(result.stdout)
        assert payload["code"] == "PREVIEW_STALE"
        assert payload["error"] == message
    else:
        assert message in result.output


def test_reset_rejects_a_preview_without_operation_id(monkeypatch) -> None:
    answers = _reset_answers()
    del answers["agent.reset.preview"]["operationId"]
    daemon = _install(monkeypatch, answers)
    result = _invoke("reset", "mobe", "--yes", "--json")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["code"] == "INVALID_RESPONSE"
    assert [method for method, _ in daemon.calls] == ["agent.reset.preview"]


def test_reset_refusal_keeps_the_daemon_code(monkeypatch) -> None:
    _install(monkeypatch, {"agent.reset.preview": RequestPortError(
        codes.USER_AGENT_IMMUTABLE, "The user agent is never reset.")})
    result = _invoke("reset", "mobe-user", "--yes", "--json")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["code"] == codes.USER_AGENT_IMMUTABLE


def test_destroy_main_agent_renders_the_stop_or_reset_hint(monkeypatch) -> None:
    refusal = RequestPortError(codes.MAIN_AGENT_UNDELETABLE, "The main Agent cannot be deleted.")
    _install(monkeypatch, {"agent.destroy.preview": refusal})
    result = _invoke("destroy", "mobe", "--yes")
    assert result.exit_code == 1
    assert "主 Agent 不能删除" in result.output
    assert "mobe agent stop" in result.output
    assert "mobe agent reset" in result.output
    as_json = _invoke("destroy", "mobe", "--yes", "--json")
    payload = json.loads(as_json.stdout)
    assert payload["ok"] is False
    assert payload["code"] == codes.MAIN_AGENT_UNDELETABLE


def test_reset_and_main_are_in_the_help_with_journey_wording() -> None:
    agent_help = _invoke("--help")
    assert agent_help.exit_code == 0
    commands = [
        line.strip("│ ").split()[0]
        for line in agent_help.output.splitlines()
        if line.startswith("│ ") and line.strip("│ ")
    ]
    assert commands.index("rename") < commands.index("reset") < commands.index("destroy")
    reset_help = _invoke("reset", "--help")
    assert "默认 harness" in reset_help.output
    list_help = _invoke("list", "--help")
    assert "--main" in list_help.output
    assert "主 Agent" in list_help.output


@pytest.mark.parametrize("mode", [["--dry-run"], ["--yes"]])
def test_teleport_main_agent_renders_the_one_per_device_refusal(monkeypatch, mode) -> None:
    refusal = RequestPortError(codes.MAIN_AGENT_NOT_MOVABLE, "The main Agent cannot move.")
    daemon = _install(monkeypatch, {"teleport.run": refusal})
    result = _invoke("teleport", "mobe", "--to", "node-2", *mode)
    assert result.exit_code == 1
    assert "主 Agent 每台设备一个，不能迁移到别的设备" in result.output
    assert [method for method, _ in daemon.calls] == ["teleport.run"]
    as_json = _invoke("teleport", "mobe", "--to", "node-2", *mode, "--json")
    payload = json.loads(as_json.stdout)
    assert payload["ok"] is False
    assert payload["code"] == codes.MAIN_AGENT_NOT_MOVABLE
