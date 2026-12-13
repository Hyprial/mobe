"""cli_claude_interactive: hooks scenarios."""

from __future__ import annotations
import os
import sys
from pathlib import Path


from mobe.core.edge.api.mcp import entry as mcp_entry

from .support import (
    _initialized_command_home as _initialized_command_home,
)


def test_claude_recovery_hook_entry_coalesces_atomic_signal(tmp_path: Path) -> None:
    signal_path = tmp_path / "session.recover"

    first = mcp_entry.main(
        ["claude-channel-recover", "--signal-path", str(signal_path)]
    )
    second = mcp_entry.main(
        ["claude-channel-recover", "--signal-path", str(signal_path)]
    )

    assert first == 0
    assert second == 0
    assert signal_path.is_file()
    assert signal_path.stat().st_mode & 0o777 == 0o600


def test_stop_hook_entry_point_is_stdlib_only_silent_and_never_fails(
    tmp_path: Path,
) -> None:
    """The Stop hook runs the real module in a fresh interpreter: it must not
    import mobe.cli / mobe.mcp (about 1 s on a loaded host, long enough
    for Claude Code's hook timeout to drop the pulse)."""

    import subprocess

    import mobe

    # The src root, so the fresh interpreter imports this checkout.
    env = {**os.environ, "PYTHONPATH": str(Path(mobe.__file__).resolve().parents[1])}
    signal_dir = tmp_path / "session.turns"
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, runpy; sys.argv=['turn_pulse','--signal-dir',sys.argv[1]];"
            "\ntry:\n runpy.run_module('mobe.core.app.turn_pulse', run_name='__main__')"
            "\nexcept SystemExit as e:\n assert e.code == 0, e.code"
            "\nheavy=[m for m in sys.modules if m.startswith(('mobe.cli','mobe.mcp','mobe.daemon'))]"
            "\nassert not heavy, heavy",
            str(signal_dir),
        ],
        env=env,
        input='{"hook_event_name":"Stop"}\n',
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout == ""
    assert len(tuple(signal_dir.iterdir())) == 1

    blocked = tmp_path / "not-a-directory"
    blocked.write_text("occupied", encoding="utf-8")
    failed = subprocess.run(
        [sys.executable, "-m", "mobe.core.app.turn_pulse", "--signal-dir", str(blocked)],
        env=env,
        input='{"hook_event_name":"Stop"}\n',
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert failed.returncode == 0, failed.stderr
    assert failed.stdout == "" and failed.stderr == ""
