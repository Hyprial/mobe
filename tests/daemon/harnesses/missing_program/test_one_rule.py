"""One rule finds the program, for the check and for the start.

A stored program that is gone is replaced by the one on PATH on every way to a start: by hand, by a message, by the
restore at daemon start and by a lifecycle ensure.
"""

from __future__ import annotations

import shutil
import time
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.lifecycle import program_check
from mobe.core.app.terminals import members
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.members import restore_member, start_ended_member
from mobe.core.domain.pac.contracts.restore import PacRestoreFacts
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.kernel import HarnessLaunchSpec
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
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
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None if "/" in name or "\\" in name else f"/bin/{name}")


def _stale(command=GONE):
    return HarnessLaunchSpec("claude", "worker", False, member="review", command=command)


@pytest.mark.parametrize("stored", ["/gone/claude", "C:\\gone\\claude.cmd", "C:\\gone\\Claude.exe"])
def test_only_the_program_under_its_own_name_is_replaced_and_its_arguments_stay(only_on_path, stored):
    assert program_check.with_program(_stale((stored, "--flag"))).command == ("/bin/claude", "--flag")


def test_a_wrapper_of_the_users_that_is_gone_is_refused_and_never_replaced(only_on_path):
    wrapper = _stale(("/private/bin/my-claude", "--flag"))
    assert program_check.with_program(wrapper) is wrapper
    text = program_check.missing_program("claude", wrapper.command, wrapper)
    assert text.startswith("The saved claude program is gone.") and "/private" not in text and "http" not in text
    assert "mobe agent start claude --name worker --member review" in text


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
        saved, = app.desired_state.load().harnesses
        assert saved.command == (("/bin/claude",) if way == "by-hand" else GONE)
    assert "startupFailure" not in _listed(app)


def _journal_commands(app):
    with app._lifecycle_manager._store._state_db.read() as db:
        rows = db.execute("SELECT json_extract(request_json, '$.target.harness.command') "
                          "FROM lifecycle_operations ORDER BY rowid").fetchall()
    return [row[0] for row in rows]


def test_a_message_start_saves_the_replaced_path_nowhere(app, interactive_member, monkeypatch, request):
    supervisor, _, _ = interactive_member
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, session_ref: None)
    _end_program(app, supervisor)
    request.getfixturevalue("only_on_path")
    row, = app.desired_state.load().harnesses
    app.desired_state.upsert_harness(replace(row, command=GONE))
    start_ended_member(app, app.agents.require("worker").uri)
    assert supervisor.launches[-1][0][0] == "/bin/claude"
    saved, = app.desired_state.load().harnesses
    assert saved.command == GONE
    assert "/bin/claude" not in str(_journal_commands(app)[-1])


def _restart_the_daemon_runtime(app, lifecycle_host):
    """A new harness runtime with no records, the same stored state, and the restore a daemon start runs."""

    connector = MemberTerminalConnector(app, inbox=SimpleNamespace(has_pending_work=lambda _: False),
                                        drain_member_turns=lambda: None, supervisor_for=members.member_supervisor)

    def channel(spec):
        return build_worker_channel(actor=app.agents.require(spec.name).uri, session_ref=str(uuid4()),
                                    mobe_home=app.mobe_home, state_dir=app.state_dir)

    launcher = HarnessLauncher(interactive_connectors={"claude": connector}, worker_channel_factory=channel,
                               python_delivery_gate=python_worker_delivery_gate)
    lifecycle_host(launcher.start, automatic_restore_allowed=connector.automatic_restore_allowed)
    app._pac_graph_authority = SimpleNamespace(restore_facts=lambda _: PacRestoreFacts(), close=lambda *_: True)
    app._restore_harnesses()
    return connector


def test_a_restore_saves_the_replaced_path_nowhere(app, interactive_member, lifecycle_host, monkeypatch, request):
    supervisor, _, _ = interactive_member
    supervisor.rows = ()
    request.getfixturevalue("only_on_path")
    row, = app.desired_state.load().harnesses
    app.desired_state.upsert_harness(replace(row, command=GONE))
    launched = len(supervisor.launches)
    connector = _restart_the_daemon_runtime(app, lifecycle_host)
    try:
        deadline = time.monotonic() + 10
        while len(supervisor.launches) == launched and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(supervisor.launches) == launched + 1
        assert supervisor.launches[-1][0][0] == "/bin/claude"
        saved, = app.desired_state.load().harnesses
        assert saved.command == GONE and saved.status == "running"
    finally:
        connector.close()
