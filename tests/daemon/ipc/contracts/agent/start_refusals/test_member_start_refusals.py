"""Interactive member start refusals that leave no launch and no agent change.

Decision record (S9 D, 2026-12-09)
- The retired CLI front launchers pinned these guarantees on their own path.
  ``mobe agent start`` now only sends ``agent.start``, so the same guarantees
  are pinned at the daemon over the real wire.
- Lives beside ``inventory/`` because that directory and its parent are at the
  seven-file limit.
"""

from __future__ import annotations

import pytest

from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix


def _recording_host(lifecycle_host):
    calls = []

    def start(spec):
        calls.append(spec)
        raise AssertionError("a refused start must not reach the terminal launcher")

    lifecycle_host(start)
    return calls


@pytest.mark.parametrize("harness", ["claude", "pi"])
def test_unknown_session_ref_is_refused_without_changing_the_agent(
    app, pinned_binary, lifecycle_host, tmp_path, harness
):
    work = tmp_path / "work"
    work.mkdir()
    app.agents.create("worker", cwd=str(work))
    before = app.agents.current("worker")
    calls = _recording_host(lifecycle_host)

    response = _wire_af_unix(
        app,
        "agent.start",
        {"name": "worker", "harness": harness, "mode": "interactive", "cwd": str(work),
         "sessionRef": "missing-native-session"},
    )

    assert response["error"]["code"] == "RESUME_SESSION_NOT_FOUND", response
    assert calls == []
    assert app.agents.current("worker") == before
    assert not app.desired_state.load().harnesses


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_resume_into_a_missing_agent_creates_nothing(app, pinned_binary, lifecycle_host, tmp_path, harness):
    work = tmp_path / "work"
    work.mkdir()
    calls = _recording_host(lifecycle_host)

    response = _wire_af_unix(
        app,
        "agent.start",
        {"name": "ghost", "harness": harness, "mode": "interactive", "cwd": str(work),
         "sessionRef": "missing-native-session"},
    )

    assert response["error"]["code"] == "AGENT_NOT_FOUND", response
    assert calls == []
    assert app.agents.current("ghost") is None
    assert not app.desired_state.load().harnesses
