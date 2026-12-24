"""The Agent row shows the refusal of the member it stands for, and only while nothing newer has happened.

A refusal that arrives after a newer start or stop of the member is not kept. When another member is the entry of the
cell, nothing recorded or cached for a different member is shown.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from mobe.core.app.application.actors import agent_start
from mobe.core.app.lifecycle import program_check
from mobe.core.app.terminals.members import start_ended_member
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_message_start import _end_program, _listed
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)


@pytest.mark.parametrize("newer", ["start", "stop"])
def test_a_late_refusal_is_not_recorded_over_a_newer_start_or_stop(app, interactive_member, monkeypatch, newer):
    supervisor, _, _ = interactive_member
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, session_ref: None)
    _end_program(app, supervisor)
    start = app.start_agent

    def refused_late(params):
        if newer == "start":
            start(params)
        else:
            app.lifecycle_down({"target": "worker", "all": False, "agentsOnly": True})
        raise DaemonRequestError(ipc_errors.HARNESS_BINARY_MISSING, "claude was not found.")

    monkeypatch.setattr(app, "start_agent", refused_late)
    start_ended_member(app, app.agents.require("worker").uri)
    assert "startupFailure" not in _listed(app)


def test_the_row_shows_nothing_of_the_own_member_when_another_is_the_entry(app, interactive_member, monkeypatch):
    stored, = app.desired_state.load().harnesses
    refusal = DaemonRequestError(ipc_errors.HARNESS_BINARY_MISSING, "claude was not found.")
    program_check.record_refused_start(app, stored, refusal, program_check.start_mark(app))
    assert _listed(app)["startupFailure"]["code"] == ipc_errors.HARNESS_BINARY_MISSING
    monkeypatch.setattr(app, "_harness_entry_member", lambda agent: "review")
    assert "startupFailure" not in _listed(app)


def test_the_row_shows_refused_codex_arguments_only_for_their_own_member(app, interactive_member, monkeypatch):
    from mobe.core.app.application.actors.agent_start.preflight import check_codex_launch

    spec = HarnessLaunchSpec("codex", "worker", False, member="review", args=("--yolo",))
    with pytest.raises(DaemonRequestError):
        check_codex_launch(app, spec, app.agents.require("worker"), None)
    assert "startupFailure" not in _listed(app)
    monkeypatch.setattr(app, "_harness_entry_member", lambda agent: "review")
    assert _listed(app)["startupFailure"]["code"] == ipc_errors.HARNESS_ARGS_INVALID


def test_a_refused_vendor_saved_on_the_agent_only_is_still_shown(app, interactive_member, monkeypatch):
    supervisor, _, _ = interactive_member
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, session_ref: None)
    _end_program(app, supervisor)
    app.agents.save(replace(app.agents.require("worker"), provider="deepseek"))

    def refuse(*args, **kwargs):
        raise DaemonRequestError(ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED, "unusable vendor")

    monkeypatch.setattr(agent_start, "check_member", refuse)
    start_ended_member(app, app.agents.require("worker").uri)
    assert _listed(app)["startupFailure"]["code"] == ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED
    assert len(supervisor.launches) == 1


def test_nothing_is_recorded_for_a_start_without_a_mark(app, interactive_member, monkeypatch):
    supervisor, _, _ = interactive_member
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, session_ref: None)
    _end_program(app, supervisor)

    def unreadable():
        raise RuntimeError("journal unreadable")

    def refused(params):
        raise DaemonRequestError(ipc_errors.HARNESS_BINARY_MISSING, "claude was not found.")

    monkeypatch.setattr(app._lifecycle_manager, "start_mark", unreadable)
    monkeypatch.setattr(app, "start_agent", refused)
    start_ended_member(app, app.agents.require("worker").uri)
    assert "startupFailure" not in _listed(app)


def test_a_start_of_another_program_drops_the_cached_codex_refusal(app, interactive_member, monkeypatch):
    from mobe.core.app.application.actors.agent_start.preflight import check_codex_launch

    supervisor, _, _ = interactive_member
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, session_ref: None)
    _end_program(app, supervisor)
    spec = HarnessLaunchSpec("codex", "worker", False, member="worker", args=("--yolo",))
    with pytest.raises(DaemonRequestError):
        check_codex_launch(app, spec, app.agents.require("worker"), None)
    assert _listed(app)["startupFailure"]["code"] == ipc_errors.HARNESS_ARGS_INVALID
    app.handle("agent.start", {"name": "worker", "harness": "claude"})
    assert "startupFailure" not in _listed(app)
