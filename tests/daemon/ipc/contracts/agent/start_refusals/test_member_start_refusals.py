"""Interactive member start refusals that leave no launch and no agent change.

Decision record (S9 D, 2026-12-09)
- The retired CLI front launchers pinned these guarantees on their own path.
  ``mobe agent start`` now only sends ``agent.start``, so the same guarantees
  are pinned at the daemon over the real wire.
- Lives beside ``inventory/`` because that directory and its parent are at the
  seven-file limit.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.kernel import HarnessLaunchSpec
from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix
from tests.support.members.model_binding import bind_launch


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
    calls = _recording_host(lifecycle_host)
    row = bind_launch(
        app,
        HarnessLaunchSpec(
            harness, "worker", False, cwd=str(work),
            session_ref="missing-native-session", status="stopped",
        ),
    )
    before = app.agents.current("worker")

    provenance = _wire_af_unix(
        app,
        "agent.start",
        {"name": "worker", "harness": harness, "cwd": str(work),
         "sessionRef": "missing-native-session"},
    )
    assert provenance["error"]["code"] == "MODEL_RESUME_MISMATCH", provenance
    assert calls == []
    assert app.agents.current("worker") == before
    assert not app.desired_state.load().harnesses

    app.desired_state.upsert_harness(row)
    response = _wire_af_unix(
        app,
        "agent.start",
        {"name": "worker", "harness": harness, "cwd": str(work),
         "sessionRef": "missing-native-session"},
    )

    assert response["error"]["code"] == "RESUME_SESSION_NOT_FOUND", response
    assert calls == []
    assert app.agents.current("worker") == before
    assert app.desired_state.load().harnesses == (row,)


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_resume_into_a_missing_agent_creates_nothing(app, pinned_binary, lifecycle_host, tmp_path, harness):
    work = tmp_path / "work"
    work.mkdir()
    calls = _recording_host(lifecycle_host)

    response = _wire_af_unix(
        app,
        "agent.start",
        {"name": "ghost", "harness": harness, "cwd": str(work),
         "sessionRef": "missing-native-session"},
    )

    assert response["error"]["code"] == "AGENT_NOT_FOUND", response
    assert calls == []
    assert app.agents.current("ghost") is None
    assert not app.desired_state.load().harnesses
def test_a_running_terminal_member_is_refused_without_asking_magpie(
    app, pinned_binary, lifecycle_host, monkeypatch, tmp_path
):
    """Magpie stopping does not change the answer for an Agent that already runs (#2994).

    The binding is written straight to the store, so the check against the Agent's cell is left out.
    """

    from mobe.core.runtime.agent.interface import logical_configuration
    from mobe.core.runtime.ports import ModelProviderError
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    monkeypatch.setattr("mobe.core.app.application.model_binding.admission.validate_cell", lambda *args: None)
    agent = app.agents.create("worker", cwd=str(tmp_path))
    selection = {"model": "group/work", "harness": "claude"}
    configuration = logical_configuration(agent.uri, selection).to_json()
    store = app.desired_state.model_binding_store
    prepared = store.prepare(agent.agent_id, agent.uri, "op-1", 0, configuration)
    store.finalize(agent.agent_id, agent.uri, "op-1", prepared.request_digest, 0)
    app.model_provider = SimpleNamespace(list_models=lambda: ("group/work",))
    launcher = _Launcher()
    lifecycle_host(launcher.start)
    start = {"name": "worker", "harness": "claude", "cwd": str(tmp_path)}
    assert app.handle("agent.start", start)["running"]
    record, before = app.agents.current("worker"), app.desired_state.load()
    asked = []

    def stopped():
        asked.append("models")
        raise ModelProviderError("gateway_offline")

    app.model_provider = SimpleNamespace(list_models=stopped)
    error = _wire_af_unix(app, "agent.start", start)["error"]

    assert error["code"] == "AGENT_ALREADY_RUNNING"
    assert "mobe agent tui attach" in error["message"]
    assert asked == []
    assert len(launcher.processes) == 1 and launcher.processes[0].running
    assert app.agents.current("worker") == record
    assert app.desired_state.load() == before
