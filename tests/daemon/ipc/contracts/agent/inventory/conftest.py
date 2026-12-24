"""Shared fixtures for the agent error-enumeration tests.

Decision record (S4 merge, 2026-12-03)
- ``pinned_binary`` moved here from ``test_start_inventory.py``: the unified
  member start tests joined this directory and use the same fixture, and a
  fixture defined twice would let the two files fake a different PATH.
"""

from __future__ import annotations
from tests.support.actor_hosts import module_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
import pytest

from contextlib import ExitStack, contextmanager
from pathlib import Path

from .enumeration import _application


@pytest.fixture(autouse=True)
def terminal_agents(monkeypatch):
    """These cases start or save terminal Agents, which Windows refuses first (#2772)."""

    monkeypatch.setattr("mobe.core.app.application.model_binding.admission.terminal_agents_supported", lambda: True)
    monkeypatch.setattr("mobe.core.app.terminals.members.terminal_agents_supported", lambda: True)


@pytest.fixture
def app():
    import tempfile

    with tempfile.TemporaryDirectory(prefix="mobe-stop-inventory-") as directory:
        application = _application(Path(directory))
        try:
            yield application
        finally:
            application._close()
            application._close_home_lease()


@pytest.fixture
def pinned_binary(monkeypatch):
    import shutil as shutil_module

    monkeypatch.setattr(shutil_module, "which", lambda name: f"/fake/bin/{name}")


@pytest.fixture
def managed_lifecycle():
    from types import SimpleNamespace
    from mobe.core.app.composition import AgentIdentityProjectionView, CorrelatedDomainEvents, HarnessPortClient
    from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor

    @contextmanager
    def install(app, start, *, register_actor=None, automatic_restore_allowed=None):
        def registration(*args):
            return SimpleNamespace(close=lambda: None)

        events = CorrelatedDomainEvents()
        actor = HarnessRuntimeActor(SimpleNamespace(start=start), event_sink=events, desired_state=app.desired_state,
                                   automatic_restore_allowed=automatic_restore_allowed, stopping=app.stop_event.is_set,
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
