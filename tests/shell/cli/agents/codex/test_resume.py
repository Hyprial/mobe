"""Strict interactive Codex resume contracts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mobe.core.edge.adapters.harness import codex

from .support import THREAD_ID, candidate
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


def _thread(cwd: Path, *, ready: bool = True) -> dict[str, object]:
    return {
        **candidate(cwd),
        "canAcceptDirectInput": ready,
        "turns": [{"id": "prior-turn", "items": [{"text": "before move"}]}],
    }


def test_codex_resume_rpc_uses_exact_id_and_new_cwd_without_history_injection(
    tmp_path: Path,
) -> None:
    server = codex.CodexInteractiveAppServer(tmp_path / "app.sock", cwd=tmp_path)
    calls: list[tuple[str, object]] = []

    def request(method: str, params: object = None) -> dict[str, object]:
        calls.append((method, params))
        return {"thread": _thread(tmp_path)}

    server.request = request  # type: ignore[method-assign]
    assert server.resume_thread(
        THREAD_ID, runtime_args=("--sandbox", "workspace-write"), model="gpt-6-astra"
    ) == (THREAD_ID, "thread/resume + thread/read")
    assert [method for method, _ in calls] == ["thread/resume", "thread/read"]
    resume = calls[0][1]
    assert isinstance(resume, dict)
    assert resume["threadId"] == THREAD_ID
    assert resume["cwd"] == str(tmp_path.resolve())
    assert resume["model"] == "gpt-6-astra"
    assert "history" not in resume
    assert "path" not in resume
    assert calls[1][1] == {"threadId": THREAD_ID, "includeTurns": True}


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("no rollout found for thread", "CODEX_RESUME_THREAD_UNKNOWN"),
        ("rollout path is outside the permitted session root", "CODEX_RESUME_OUTSIDE_SCOPE"),
        ("native resume transport failed", "CODEX_RESUME_RPC_FAILED"),
    ],
)
def test_codex_resume_rpc_maps_distinct_failures(
    tmp_path: Path, message: str, code: str
) -> None:
    server = codex.CodexInteractiveAppServer(tmp_path / "app.sock", cwd=tmp_path)

    def request(_method: str, _params: object = None) -> dict[str, object]:
        raise codex.CodexAppServerRpcError(message)

    server.request = request  # type: ignore[method-assign]
    error_type = getattr(codex, "CodexInteractiveResumeError", RuntimeError)
    with pytest.raises(error_type) as raised:
        server.resume_thread(THREAD_ID)
    assert raised.value.code == code


def test_codex_resume_confirmation_waits_for_input_and_rejects_wrong_identity(
    tmp_path: Path,
) -> None:
    server = codex.CodexInteractiveAppServer(tmp_path / "app.sock", cwd=tmp_path)
    results = iter(
        [
            {"thread": _thread(tmp_path, ready=False)},
            {"thread": {**_thread(tmp_path), "id": "wrong-thread"}},
        ]
    )
    server.request = lambda *_args, **_kwargs: next(results)  # type: ignore[method-assign]
    pending_type = getattr(codex, "CodexInteractiveResumePending", RuntimeError)
    error_type = getattr(codex, "CodexInteractiveResumeError", RuntimeError)
    with pytest.raises(pending_type):
        server.confirm_resumed_thread(THREAD_ID)
    with pytest.raises(error_type) as raised:
        server.confirm_resumed_thread(THREAD_ID)
    assert raised.value.code == "CODEX_RESUME_TUI_ATTACH_FAILED"


@pytest.mark.usefixtures("terminal_agents")
def test_start_leaves_omitted_resume_cwd_to_daemon(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def request(method, params, **kwargs):
        calls.append((method, params))
        return {"ok": True, "sessionRef": THREAD_ID}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    result = CliRunner().invoke(_cli_root_app, [
        "agent", "start", "codex", "--name", "codex-tui", "--resume", THREAD_ID, "--json",
    ])
    assert result.exit_code == 0, result.output
    assert calls == [("agent.start", {"name": "codex-tui", "harness": "codex", "mode": "interactive", "sessionRef": THREAD_ID})]


@pytest.mark.usefixtures("terminal_agents")
def test_start_rejects_invalid_interactive_codex_resume_cwd_before_the_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    methods: list[str] = []

    def request(method: str, params: dict[str, object] | None = None, **_kwargs: object) -> dict[str, object]:
        methods.append(method)
        return {"ok": True}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    missing = tmp_path / "missing"
    result = CliRunner().invoke(
        _cli_root_app,
        [
            "agent",
            "start",
            "codex",
            "--name",
            "codex-tui",
            "--resume",
            THREAD_ID,
            "--cwd",
            str(missing),
            "--json",
        ],
    )
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == "INVALID_CWD"
    assert "agent.start" not in methods
