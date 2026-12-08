"""tui_tmux: channel projection scenarios."""

from __future__ import annotations
from pathlib import Path
from mobe.core.app import DesiredState, InteractiveSession
from mobe.core.runtime.agent.desired_state import DesiredStateStore


def test_interactive_session_tmux_session_round_trips(tmp_path: Path) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    session = InteractiveSession(
        actor="agent:op:node-1:alice",
        cwd="/work/alice",
        command=("claude",),
        source="claude-channel",
        session_ref="session-1",
        tmux_session="mobe-agent-op-node-1-alice",
    )
    store.save(DesiredState(interactive_sessions=(session,)))

    reloaded = store.load().interactive_sessions[0]
    assert reloaded.tmux_session == "mobe-agent-op-node-1-alice"
    assert reloaded.to_json()["tmuxSession"] == "mobe-agent-op-node-1-alice"
