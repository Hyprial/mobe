"""One rule finds the program, for the check and for the start.

A stored program that is gone is replaced by the one on PATH on every way to a start: by hand, by a message, by the
restore at daemon start and by a lifecycle ensure.
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.lifecycle import program_check
from mobe.core.app.terminals.members import restore_member, start_ended_member
from mobe.kernel import HarnessLaunchSpec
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

GONE = ("/gone/claude",)


@pytest.fixture
def only_on_path(monkeypatch):
    monkeypatch.delenv("MOBE_CLAUDE_EXECUTABLE", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None if name.startswith("/") else f"/bin/{name}")


def _stale(spec=None):
    return HarnessLaunchSpec("claude", "worker", False, member="review", command=GONE)


def test_the_restore_hands_the_runtime_the_program_on_path(only_on_path):
    from mobe.core.app.composition.harness_ports import HarnessPortClient

    client = object.__new__(HarnessPortClient)
    sent = []
    client.call = lambda command, *_: sent.append(command) or SimpleNamespace(result=None)
    client.restore((_stale(),))
    assert [spec.command for spec in sent[0].specs] == [("/bin/claude",)]


def test_a_port_start_hands_the_runtime_the_program_on_path(only_on_path):
    from mobe.core.app.composition.harness_ports import HarnessPortClient

    client = object.__new__(HarnessPortClient)
    sent = []
    client.call = lambda command, *_: sent.append(command) or SimpleNamespace(changed=True)
    assert client.start(_stale()) is True
    assert sent[0].spec.command == ("/bin/claude",)


def test_a_lifecycle_ensure_hands_the_runtime_the_program_on_path(only_on_path):
    from mobe.core.app.composition.views import harness_launch_projection
    from mobe.core.app.lifecycle.atomic_lifecycle_ports import HarnessLifecycleDomainPort
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand
    from mobe.kernel import LifecycleMutationRequest, PortAdmission

    port = object.__new__(HarnessLifecycleDomainPort)
    port.domain = "harness"
    port._generation = port._version = lambda: 1
    port._router = SimpleNamespace(publish=lambda *a, **k: None)
    sent = []
    port._submit_domain = lambda request: sent.append(request) or PortAdmission.CLOSING
    payload = EnsureHarnessCommand("c", harness_launch_projection(_stale()))
    port._perform(LifecycleMutationRequest("c", "a", "operation", None, payload))
    assert sent[0].payload.spec.command == ("/bin/claude",)


def test_a_claude_variable_that_names_nothing_is_passed_over(only_on_path, monkeypatch):
    monkeypatch.setenv("MOBE_CLAUDE_EXECUTABLE", "/gone/claude-build")
    assert program_check.missing_program("claude", None) is None
    assert program_check.with_program(HarnessLaunchSpec("claude", "worker", False)).command == ("/bin/claude",)


def test_a_program_found_nowhere_stays_as_stored_and_is_refused(monkeypatch):
    monkeypatch.delenv("MOBE_CLAUDE_EXECUTABLE", raising=False)
    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    assert program_check.with_program(_stale()).command == GONE
    assert program_check.missing_program("claude", GONE).startswith("claude was not found.")


@pytest.mark.parametrize("way", ["by-hand", "message", "restore"])
def test_a_stored_path_that_is_gone_does_not_refuse_a_start(app, interactive_member, monkeypatch, request, way):
    supervisor, _, _ = interactive_member
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, session_ref: None)
    if way == "restore":
        supervisor.rows = ()
        monkeypatch.setattr(app._harnesses, "status", lambda: ())
    else:
        _end_program(app, supervisor)
    request.getfixturevalue("only_on_path")
    row, = app.desired_state.load().harnesses
    app.desired_state.upsert_harness(replace(row, command=GONE))
    if way == "restore":
        after, = app.desired_state.load().harnesses
        assert restore_member(app, app.desired_state.load(), after) is True
    else:
        if way == "message":
            start_ended_member(app, app.agents.require("worker").uri)
        else:
            app.handle("agent.start", {"name": "worker", "harness": "claude"})
        assert supervisor.launches[-1][0][0] == "/bin/claude"
    assert "startupFailure" not in _listed(app)
