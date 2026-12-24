"""Refused starts through the real lifecycle coordinator, notice thread, dormant wake and restore.

Every case builds a real daemon application. `which` stands for the PATH; a service grant stands for an Agent whose
keys a terminal must not get.
"""

import os
import shutil
import time
from uuid import uuid4
from functools import partial
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.wiring import cell_runtime
from mobe.core.app.terminals import members
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.members import restore_member, start_ended_member
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.app.terminals.notices import AgentNotices
from mobe.core.domain.pac.contracts.restore import PacRestoreFacts
from mobe.core.runtime.ports import TerminalEvidence
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_message_start import _end_program, _journal_rows, _listed
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from tests.daemon.harnesses.actors.authority.support import _Process, _wait_for
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    application,
)

HOUR_MS = 60 * 60 * 1000


def _which_without(monkeypatch, *gone):
    found = shutil.which
    monkeypatch.delenv("MOBE_CLAUDE_EXECUTABLE", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None if os.path.basename(name) in gone else found(name, *a, **k))
    return found


def _ended(app, supervisor, monkeypatch):
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, session_ref: None)
    address = app.agents.require("worker").uri
    start_ended_member(app, address)
    _end_program(app, supervisor)
    return address


def _keyed(app, monkeypatch):
    grant = SimpleNamespace(grant_id="g1", logical_launch_purpose=lambda: "service")
    monkeypatch.setattr(app._agent_registry, "secret_inventory", lambda actor: [grant])


def test_the_notice_thread_is_free_again_when_the_refusal_cannot_be_kept(app, interactive_member, monkeypatch):
    supervisor, _, _ = interactive_member
    address = _ended(app, supervisor, monkeypatch)
    found = _which_without(monkeypatch, "claude")

    def broken(*args):
        raise RuntimeError("journal unavailable")

    monkeypatch.setattr(app._lifecycle_manager, "record_refusal", broken)
    notices = AgentNotices(lambda: None, pending=lambda _: False, start=partial(start_ended_member, app),
                           changed=lambda _: None, refused=lambda *_: None)
    notices.arrived(address)
    _wait_for(lambda: not notices._busy)
    assert len(supervisor.launches) == 1

    monkeypatch.setattr(shutil, "which", found)
    notices.arrived(address)
    _wait_for(lambda: len(supervisor.launches) == 2)


def test_a_restore_marks_the_row_failed_when_the_refusal_cannot_be_kept(app, interactive_member, monkeypatch):
    supervisor, stored, _ = interactive_member
    supervisor.rows = ()
    _which_without(monkeypatch, "claude")

    def broken(*args):
        raise RuntimeError("journal unavailable")

    monkeypatch.setattr(app._lifecycle_manager, "record_refusal", broken)
    assert restore_member(app, app.desired_state.load(), stored) is False
    after, = app.desired_state.load().harnesses
    assert after.status == "failed"


def test_a_configured_claude_program_is_enough_without_one_on_path(app, interactive_member, monkeypatch, tmp_path):
    supervisor, _, _ = interactive_member
    _which_without(monkeypatch, "claude")
    configured = tmp_path / "configured" / "claude-build"
    configured.parent.mkdir()
    configured.write_text("#!/bin/sh\n")
    configured.chmod(0o755)
    monkeypatch.setenv("MOBE_CLAUDE_EXECUTABLE", str(configured))
    fake = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: name if name == str(configured) else fake(name, *a, **k))
    app.agents.create("other")
    app.handle("agent.start", {"name": "other", "harness": "claude", "cwd": str(tmp_path)})
    assert supervisor.launches[-1][0][0] == str(configured)


@pytest.mark.parametrize("path", ["by-hand", "message", "restore"])
def test_a_keyed_agent_gets_the_same_code_on_every_path(app, interactive_member, monkeypatch, tmp_path, path):
    supervisor, stored, _ = interactive_member
    address = None if path == "restore" else _ended(app, supervisor, monkeypatch)
    _keyed(app, monkeypatch)
    expected = ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
    if path == "by-hand":
        with pytest.raises(DaemonRequestError) as refused:
            app.handle("agent.start", {"name": "worker", "harness": "claude"})
        assert refused.value.code == expected
    else:
        if path == "message":
            start_ended_member(app, address)
        else:
            supervisor.rows = ()
            monkeypatch.setattr(app._harnesses, "status", lambda: ())
            assert restore_member(app, app.desired_state.load(), stored) is False
        assert _listed(app)["startupFailure"]["code"] == expected
    assert len(supervisor.launches) == 1


def test_the_provider_refusal_reaches_a_caller_under_its_own_code(app, interactive_member, monkeypatch):
    from mobe.core.app.application.actors import agent_start
    from mobe.core.edge.api.request_catalog.agent import start as catalog

    supervisor, _, _ = interactive_member
    _ended(app, supervisor, monkeypatch)

    def refuse(*args, **kwargs):
        raise DaemonRequestError(ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED, "unusable provider")

    monkeypatch.setattr(agent_start, "check_member", refuse)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("agent.start", {"name": "worker", "harness": "claude"})
    assert refused.value.code == ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED
    assert any(item.code == ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED
               for value in vars(catalog).values() if isinstance(value, tuple)
               for item in value if hasattr(item, "code"))


def test_a_stored_path_that_is_gone_starts_the_program_found_on_path(app, lifecycle_host, pinned_binary, tmp_path):
    launched = []

    def launch(spec):
        launched.append(spec)
        return _Process()

    agent = app.agents.create("worker")
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        "claude", agent.actor, False, cwd=str(tmp_path), command=(str(tmp_path / "gone" / "claude"),), status="stopped"))
    lifecycle_host(launch)
    started = app.handle("agent.start", {"name": agent.actor, "harness": "claude"})
    assert started["running"] is True, started
    assert launched[0].command != (str(tmp_path / "gone" / "claude"),)


def test_only_a_new_message_starts_a_wake_that_missed_its_program_again(app, lifecycle_host, pinned_binary, monkeypatch):
    launched = []

    def launch(spec):
        launched.append(spec)
        return _Process()

    app.agents.create("worker")
    assert app.agents.record_activity("worker") is True
    app.desired_state.upsert_harness(HarnessLaunchSpec(harness="codex", name="worker", headless=False))
    lifecycle_host(launch)
    app._pac_graph_authority = SimpleNamespace(restore_facts=lambda _: PacRestoreFacts(), close=lambda *_: True)
    later = int(time.time() * 1000) + 17 * HOUR_MS
    app._restore_now_ms = lambda: later
    monkeypatch.setattr(members, "restore_member", lambda *_: True)
    app._restore_harnesses()
    assert app.agents.projection("worker").restore_disposition is not None

    found = _which_without(monkeypatch, "codex")
    assert not app._wake_dormant_agent("worker", reason="pending-work", new_message=True)
    assert _listed(app)["startupFailure"]["code"] == ipc_errors.HARNESS_BINARY_MISSING
    monkeypatch.setattr(shutil, "which", found)
    assert not app._wake_dormant_agent("worker", reason="pending-work")
    assert not launched
    assert app._wake_dormant_agent("worker", reason="pending-work", new_message=True)
    assert len(launched) == 1


def test_the_row_never_names_the_program_of_another_member(app, interactive_member):
    from mobe.core.app.lifecycle.program_check import record_refused_start, start_mark

    stored, = app.desired_state.load().harnesses
    other = HarnessLaunchSpec(harness="codex", name="worker", headless=False, member="review", cwd=stored.cwd)
    app.desired_state.upsert_harness(other)
    before = _journal_rows(app)
    refusal = DaemonRequestError(ipc_errors.HARNESS_BINARY_MISSING, "codex was not found.")
    record_refused_start(app, other, refusal, start_mark(app))
    assert _journal_rows(app) == before + 1
    assert "startupFailure" not in _listed(app)


@pytest.fixture
def cell_terminal(tmp_path, monkeypatch, managed_lifecycle):
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: f"/fake/bin/{name}")
    app = application(tmp_path / "daemon")
    supervisor = Supervisor()
    monkeypatch.setattr(members, "member_supervisor", lambda _: supervisor)
    connector = MemberTerminalConnector(app, inbox=SimpleNamespace(has_pending_work=lambda _: False),
                                        drain_member_turns=lambda: None, supervisor_for=members.member_supervisor)

    def channel(spec):
        return build_worker_channel(actor=app.agents.require(spec.name).uri, session_ref=str(uuid4()),
                                    mobe_home=app.mobe_home, state_dir=app.state_dir)

    launcher = HarnessLauncher(interactive_connectors={"claude": connector}, worker_channel_factory=channel,
                               python_delivery_gate=python_worker_delivery_gate)
    with managed_lifecycle(app, launcher.start, automatic_restore_allowed=connector.automatic_restore_allowed):
        try:
            yield app, supervisor
        finally:
            connector.close()


def test_added_entry_shows_why(cell_terminal, monkeypatch):
    app, supervisor = cell_terminal
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, session_ref: None)
    app.agents.create("worker")
    assert cell_runtime(app) is not None
    cell = app.handle("agent.cell.get", {"name": "worker"}, _trusted_message_origin="ipc")["cell"]
    updated = app.handle("agent.cell.update", {
        "name": "worker", "expectedRevision": cell["revision"], "members": [{"ref": "harness", "role": "harness"}],
        "params": {**cell["params"], "cell.entry": "harness", "cell.members": {"harness": {"kind": "claude"}}},
    }, _trusted_message_origin="ipc")
    assert updated["ok"], updated

    def listed():
        row, = [item for item in app.handle("agent.list", {})["agents"] if item["actor"] == "worker"]
        return row

    app.handle("agent.start", {"name": "worker", "member": "harness", "harness": "claude"})
    print("AGENT", {key: listed().get(key) for key in ("preferredHarness", "lastHarness", "cwd", "model", "provider")})
    stored, = app.desired_state.load().harnesses
    print("ROW", stored.member, stored.cwd, stored.status)
    supervisor.rows = tuple(replace(item, evidence=TerminalEvidence.PROGRAM_ENDED) for item in supervisor.rows)

    def stopped():
        app._harnesses.reconcile()
        return all(row.status == "stopped" for row in app.desired_state.load().harnesses)

    _wait_for(stopped)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None)
    start_ended_member(app, app._agent_address("worker@harness", app.agents.require("worker").owner))
    with app._lifecycle_manager._store._state_db.read() as db:
        print("JOURNAL", db.execute("SELECT error_code, json_extract(request_json,'$.target.actor'), "
                                    "json_extract(request_json,'$.target.harness.cwd') FROM lifecycle_operations "
                                    "ORDER BY rowid DESC LIMIT 1").fetchone())
    print("AFTER", {key: listed().get(key) for key in ("preferredHarness", "lastHarness", "cwd", "startupFailure")})
    assert listed()["startupFailure"]["code"] == ipc_errors.HARNESS_BINARY_MISSING
    assert listed()["startupFailure"]["message"].startswith("claude ")
