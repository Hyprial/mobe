"""Interactive member start refusals that leave no launch and no agent change.

Decision record (S9 D, 2026-12-09)
- The retired CLI front launchers pinned these guarantees on their own path.
  ``mobe agent start`` now only sends ``agent.start``, so the same guarantees
  are pinned at the daemon over the real wire.
- Lives beside ``inventory/`` because that directory and its parent are at the
  seven-file limit.

Terminal mode where it is not supported (#2772)
- The tests replace the kernel question, so the Windows refusal is checked on
  every platform; the last test asks the real question on Windows.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix


def _recording_host(lifecycle_host):
    calls = []

    def start(spec):
        calls.append(spec)
        raise AssertionError("a refused start must not reach the terminal launcher")

    lifecycle_host(start)
    return calls


@pytest.fixture
def terminal_agents(monkeypatch):
    """The older cases below test what follows the platform refusal (#2772)."""

    monkeypatch.setattr("mobe.core.app.application.model_binding.admission.terminal_agents_supported", lambda: True)


@pytest.mark.parametrize("harness", ["claude", "pi"])
def test_unknown_session_ref_is_refused_without_changing_the_agent(
    terminal_agents, app, pinned_binary, lifecycle_host, tmp_path, harness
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
def test_resume_into_a_missing_agent_creates_nothing(
    terminal_agents, app, pinned_binary, lifecycle_host, tmp_path, harness
):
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


def _without_terminal_agents(monkeypatch):
    from mobe.core.app.application.model_binding import admission

    monkeypatch.setattr(admission, "terminal_agents_supported", lambda: False, raising=False)


def _assert_terminal_refusal(code, data, message):
    assert code == "MODEL_COMBINATION_UNSUPPORTED", message
    assert data == {"phase": "admission", "reason": "mode"}
    assert message.startswith("Windows does not support terminal Agents")


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
@pytest.mark.parametrize("session_ref", [None, "earlier-session"])
def test_unsupported_terminal_start_leaves_no_agent_record(
    app, pinned_binary, lifecycle_host, monkeypatch, tmp_path, harness, session_ref
):
    _without_terminal_agents(monkeypatch)
    calls = _recording_host(lifecycle_host)
    before = app.desired_state.load()

    response = _wire_af_unix(
        app,
        "agent.start",
        {"name": "ghost", "harness": harness, "mode": "interactive", "cwd": str(tmp_path),
         **({"sessionRef": session_ref} if session_ref else {})},
    )

    error = response["error"]
    _assert_terminal_refusal(error["code"], error["data"], error["message"])
    assert calls == []
    assert app.agents.current("ghost") is None
    assert app.desired_state.load() == before


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_relaunch_of_a_stored_terminal_member_is_refused_unchanged(
    app, pinned_binary, lifecycle_host, monkeypatch, tmp_path, harness
):
    """The relaunch and restart paths send the stored launch to the funnel, not to ``agent.start``."""

    from mobe.kernel import DaemonRequestError

    app.agents.create("worker", cwd=str(tmp_path))
    _without_terminal_agents(monkeypatch)
    calls = _recording_host(lifecycle_host)
    record, before = app.agents.current("worker"), app.desired_state.load()

    with pytest.raises(DaemonRequestError) as refused:
        app._ipc_lifecycle_start("lifecycle.start", {
            "provider": harness, "name": "worker", "headless": False, "cwd": str(tmp_path)})

    _assert_terminal_refusal(refused.value.code, refused.value.data, str(refused.value))
    assert refused.value.permanent_start_failure
    assert calls == []
    assert app.agents.current("worker") == record
    assert app.desired_state.load() == before


def test_a_running_terminal_member_is_refused_without_asking_magpie(
    terminal_agents, app, pinned_binary, lifecycle_host, monkeypatch, tmp_path
):
    """Magpie stopping does not change the answer for an Agent that already runs (#2994).

    The binding is written straight to the store, so the check against the Agent's cell is left out.
    """

    from mobe.core.runtime.agent.interface import logical_configuration
    from mobe.core.runtime.ports import ModelProviderError
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    monkeypatch.setattr("mobe.core.app.application.model_binding.admission.validate_cell", lambda *args: None)
    agent = app.agents.create("worker", cwd=str(tmp_path))
    selection = {"model": "group/work", "harness": "claude", "mode": "interactive"}
    configuration = logical_configuration(agent.uri, selection).to_json()
    store = app.desired_state.model_binding_store
    prepared = store.prepare(agent.agent_id, agent.uri, "op-1", 0, configuration)
    store.finalize(agent.agent_id, agent.uri, "op-1", prepared.request_digest, 0)
    app.model_provider = SimpleNamespace(list_models=lambda *, start: ("group/work",))
    launcher = _Launcher()
    lifecycle_host(launcher.start)
    start = {"name": "worker", "harness": "claude", "mode": "interactive", "cwd": str(tmp_path)}
    assert app.handle("agent.start", start)["running"]
    record, before = app.agents.current("worker"), app.desired_state.load()
    asked = []

    def stopped(*, start):
        asked.append(start)
        raise ModelProviderError("gateway_offline")

    app.model_provider = SimpleNamespace(list_models=stopped)
    error = _wire_af_unix(app, "agent.start", start)["error"]

    assert error["code"] == "AGENT_ALREADY_RUNNING"
    assert "mobe agent tui attach" in error["message"]
    assert asked == []
    assert len(launcher.processes) == 1 and launcher.processes[0].running
    assert app.agents.current("worker") == record
    assert app.desired_state.load() == before


def test_daemon_restart_does_not_ask_the_terminal_host_where_unsupported(monkeypatch):
    from mobe.core.app.terminals import members

    monkeypatch.setattr(members, "terminal_agents_supported", lambda: False, raising=False)
    monkeypatch.setattr(members, "launch_resource_token", lambda *_: "token")
    monkeypatch.setattr(members, "member_supervisor", lambda _: pytest.fail("the terminal host was asked"))
    app = SimpleNamespace(agents=SimpleNamespace(get=lambda _: SimpleNamespace(agent_id="a.worker")))
    row = SimpleNamespace(headless=False, harness="claude", name="worker", member="worker", status="running")

    assert members.restore_member(app, None, row) is True


@pytest.mark.skipif(sys.platform != "win32", reason="asks the real platform question on Windows")
def test_windows_refuses_a_terminal_start_without_an_agent_record(app, pinned_binary, lifecycle_host, tmp_path):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
    from mobe.kernel import DaemonRequestError

    calls = _recording_host(lifecycle_host)
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(app, "agent.start", {
            "name": "ghost", "harness": "claude", "mode": "interactive", "cwd": str(tmp_path),
        }, trusted_message_origin="ipc")

    _assert_terminal_refusal(refused.value.code, refused.value.data, str(refused.value))
    assert calls == []
    assert app.agents.current("ghost") is None
    assert not app.desired_state.load().harnesses
