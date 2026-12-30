"""Shared fixtures for the agent error-enumeration tests.

Decision record (S4 merge, 2026-12-03)
- ``pinned_binary`` moved here from ``test_start_inventory.py``: the unified
  member start tests joined this directory and use the same fixture, and a
  fixture defined twice would let the two files fake a different PATH.
"""

from __future__ import annotations
from tests.support.actor_hosts import module_actor_host_registry

from mobe.core.app.composition.cells import cell_runtime
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
import pytest

from contextlib import ExitStack, contextmanager
from pathlib import Path

from tests.support.members.model_binding import Provider

from .enumeration import _application


@pytest.fixture
def app():
    import tempfile

    with tempfile.TemporaryDirectory(prefix="mobe-stop-inventory-") as directory:
        application = _application(Path(directory))
        application.model_provider = Provider()
        try:
            yield application
        finally:
            application._close()
            application._close_home_lease()


@pytest.fixture
def pinned_binary(monkeypatch):
    import shutil as shutil_module

    monkeypatch.setattr(shutil_module, "which", lambda name: f"/fake/bin/{name}")


def _observed_launcher(app, start, patches):
    """Publish terminal observations for the process-only launch doubles."""
    from dataclasses import replace
    from threading import Lock
    from types import SimpleNamespace
    from uuid import uuid4

    from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts, member_launch_policy
    from mobe.core.app.terminals import members
    from mobe.core.app.terminals.connector import _launch_digest
    from mobe.core.app.terminals.supervisor import PrivateCoreSupervisor
    from mobe.core.domain.cells.ports import MemberTurnSet
    from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence

    launches = []
    lock = Lock()
    host = None

    def observe(supervisor):
        read = supervisor.member_snapshot

        def snapshot(key):
            with lock:
                rows = tuple(
                    row if process.running else replace(row, evidence=TerminalEvidence.PROGRAM_ENDED)
                    for row, process in launches if row.key == key
                )
            return rows or read(key)

        patches.setattr(supervisor, "member_snapshot", snapshot)
        turns_for = AppLocalMemberFacts.turns_for

        def turns(facts, spec):
            found = turns_for(facts, spec)
            if (
                found is None
                or facts._app is not app
                or getattr(facts._app, "_member_terminal_connector", None) is not None
            ):
                return found
            return MemberTurnSet(complete=True)

        patches.setattr(AppLocalMemberFacts, "turns_for", turns)

    def launch(spec):
        nonlocal host
        if spec.headless or spec.harness not in {"claude", "codex", "pi", "agy"}:
            return start(spec)
        agent = app.agents.get(spec.name)
        if agent is None:
            return start(spec)
        supervisor = members.member_supervisor(app)
        if not isinstance(supervisor, PrivateCoreSupervisor):
            return start(spec)
        policy = member_launch_policy(app, spec)
        digest = _launch_digest(app, agent, spec, SimpleNamespace(authority=policy))
        process = start(spec)
        ref = uuid4().hex
        row = ObservedTerminal(
            MemberTerminalKey(agent.agent_id, spec.member or spec.name, "tui"),
            ref, TerminalEvidence.LIVE, spec_digest=digest, core_id="inventory", launch_id=ref,
            process_pid=process.pid,
        )
        with lock:
            launches.append((row, process))
            if host is None:
                observe(supervisor)
                host = supervisor
        return process

    return launch


@pytest.fixture
def managed_lifecycle(monkeypatch):
    from types import SimpleNamespace
    from mobe.core.app.composition import AgentIdentityProjectionView, CorrelatedDomainEvents, HarnessPortClient
    from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor

    @contextmanager
    def install(app, start, *, register_actor=None, automatic_restore_allowed=None):
        app.model_provider = Provider()
        assert cell_runtime(app) is not None

        def registration(*args):
            return SimpleNamespace(close=lambda: None)

        events = CorrelatedDomainEvents()
        launch = _observed_launcher(app, start, monkeypatch)
        actor = HarnessRuntimeActor(SimpleNamespace(start=launch), event_sink=events, desired_state=app.desired_state,
                                   automatic_restore_allowed=automatic_restore_allowed,
                                   agent_identity=AgentIdentityProjectionView(app._agent_session_domains), actor_host_fallback=module_actor_host_registry, desired_state_io_factory=DesiredStateIoPort, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
        app._harnesses = HarnessPortClient(actor, events)
        app._inbox = SimpleNamespace(receive=lambda _: None, has_received=lambda _: False, has_fetched=lambda _: False,
                                     discard_retries=lambda **_: None)
        app._presence = SimpleNamespace(actor_online=lambda _: False, is_blocked=lambda _: False)
        app._start_lifecycle_manager(transport=SimpleNamespace(declare_liveliness=registration, subscribe=registration, declare_queryable=registration),
                                     inbox=app._inbox, local_delivery=SimpleNamespace(register_actor=register_actor or registration), harnesses=app._harnesses)
        try:
            yield app
        finally:
            try:
                app._close()
            finally:
                actor.close_runtime(15)

    return install


@pytest.fixture
def lifecycle_host(app, managed_lifecycle):
    with ExitStack() as stack:
        def install(start, **kwargs):
            stack.enter_context(managed_lifecycle(app, start, **kwargs))

        yield install
