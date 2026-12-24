"""Retained Pi foreground helper and public CLI argument-validation regressions.

The member-terminal start and TTY receipt are covered in tui/test_attach.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
import subprocess as _cli_subprocess
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


pytestmark = pytest.mark.usefixtures("terminal_agents")


@pytest.fixture()
def launch_rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    mobe_home = tmp_path / "home"
    mobe_home.mkdir(mode=0o700)
    monkeypatch.setenv("MOBE_HOME", str(mobe_home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))

    rig: dict[str, Any] = {"daemon_calls": [], "observed": {}}

    def daemon_request(
        method: str, params: dict[str, Any] | None = None, *, timeout: float = 15.0
    ) -> dict[str, Any]:
        rig["daemon_calls"].append((method, params or {}))
        return {"daemon": {"running": True, "nodeId": "node-1", "owner": "op"}}

    def spawn(argv: list[str], **_kwargs: Any) -> None:
        rig["observed"]["spawned"] = list(argv)
        raise AssertionError("the CLI must not spawn an interactive harness")

    monkeypatch.setattr(_cli_support, "_daemon_request", daemon_request)
    monkeypatch.setattr(_cli_subprocess, "Popen", spawn)
    return rig


@pytest.mark.parametrize(
    "flag",
    [
        "--session-id",
        "--session",
        "--fork",
        "--continue",
        "-c",
        "--resume",
        "-r",
        "--mode",
        "--print",
        "-p",
        "--no-session",
    ],
)
def test_start_pi_rejects_session_identity_flags_before_any_daemon_call(
    launch_rig: dict[str, Any], tmp_path: Path, flag: str
) -> None:
    result = CliRunner().invoke(
        _cli_root_app,
        [
            "agent",
            "start",
            "pi",
            "--name",
            "pi-tui",
            "--cwd",
            str(tmp_path),
            "--",
            flag,
            "value",
        ],
    )

    assert result.exit_code != 0
    assert "mobe owns" in result.output
    assert launch_rig["daemon_calls"] == []
    assert "spawned" not in launch_rig["observed"]


def test_pi_session_id_translation_is_deterministic_and_lossless() -> None:
    from mobe.core.edge.adapters.harness.pi.session import pi_session_id

    assert pi_session_id("clean-ref_1.2") == "clean-ref_1.2"
    assert pi_session_id("squire:alw:usrb") == "squire.alw.usrb"
    assert pi_session_id("a:b/c d") == "a.b.c.d"
    # The RPC connector consumes the same translation (one boundary, #192).
    from mobe.core.edge.adapters.harness.pi.rpc_client import _pi_session_id

    assert _pi_session_id is pi_session_id


def test_start_claude_interactive_routes_to_daemon(launch_rig: dict[str, Any], tmp_path: Path) -> None:
    result = CliRunner().invoke(
        _cli_root_app,
        ["agent", "start", "claude", "--name", "cc-tui", "--cwd", str(tmp_path), "--json"],
    )
    assert result.exit_code == 0, result.output
    assert launch_rig["daemon_calls"] == [("agent.start", {
        "name": "cc-tui", "cwd": str(tmp_path), "harness": "claude", "mode": "interactive",
    })]
    assert not launch_rig["observed"]
