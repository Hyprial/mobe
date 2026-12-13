"""Reviewed Codex resume matrix retained in the current split test layout."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from mobe.core.edge.adapters.harness import codex

from ..support import THREAD_ID
from mobe.cli.commands.common.root import app as _cli_root_app
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


@pytest.mark.parametrize("phase", ["resume", "history"])
@pytest.mark.parametrize(
    "failure",
    [ConnectionError("socket closed"), TimeoutError("request timed out"), None],
    ids=["connection", "timeout", "non-object"],
)
def test_codex_resume_rpc_normalizes_transport_and_non_object_failures(
    tmp_path: Path, phase: str, failure: BaseException | None
) -> None:
    server = codex.CodexInteractiveAppServer(tmp_path / "app.sock", cwd=tmp_path)
    calls = 0

    def request(_method: str, _params: object = None) -> object:
        nonlocal calls
        calls += 1
        if phase == "history" and calls == 1:
            return {
                "thread": {
                    "id": THREAD_ID,
                    "cwd": str(tmp_path.resolve()),
                    "canAcceptDirectInput": True,
                    "turns": [],
                }
            }
        if failure is not None:
            raise failure
        return None

    server.request = request  # type: ignore[method-assign]
    with pytest.raises(codex.CodexInteractiveResumeError) as raised:
        server.resume_thread(THREAD_ID)
    assert raised.value.code == "CODEX_RESUME_RPC_FAILED"
    assert calls == (1 if phase == "resume" else 2)


@pytest.mark.parametrize(
    "result",
    [
        None,
        {},
        {"thread": None},
        {"thread": {"id": THREAD_ID, "cwd": "{cwd}", "canAcceptDirectInput": True}},
        {
            "thread": {
                "id": THREAD_ID,
                "cwd": "{cwd}",
                "canAcceptDirectInput": True,
                "turns": None,
            }
        },
    ],
    ids=[
        "non-object",
        "missing-thread",
        "non-object-thread",
        "missing-turns",
        "non-list-turns",
    ],
)
def test_codex_resume_attachment_malformed_results_use_attach_failure_code(
    tmp_path: Path, result: object
) -> None:
    server = codex.CodexInteractiveAppServer(tmp_path / "app.sock", cwd=tmp_path)
    if isinstance(result, dict):
        thread = result.get("thread")
        if isinstance(thread, dict) and thread.get("cwd") == "{cwd}":
            thread["cwd"] = str(tmp_path.resolve())
    server.request = lambda _method, _params=None: result  # type: ignore[method-assign,return-value]

    with pytest.raises(codex.CodexInteractiveResumeError) as raised:
        server.confirm_resumed_thread(THREAD_ID)
    assert raised.value.code == "CODEX_RESUME_TUI_ATTACH_FAILED"


def test_start_help_says_interactive_codex_resume_requires_existing_agent() -> None:
    import click

    result = CliRunner().invoke(_cli_root_app, ["agent", "start", "--help"])

    assert result.exit_code == 0, result.output
    assert "interactive codex requires an existing agent" in " ".join(
        click.unstyle(result.stdout).lower().replace("│", " ").split()
    )
