"""Shared fixtures for the agent error-enumeration tests.

Decision record (S4 merge, 2026-12-03)
- ``pinned_binary`` moved here from ``test_start_inventory.py``: the unified
  member start tests joined this directory and use the same fixture, and a
  fixture defined twice would let the two files fake a different PATH.
"""

from __future__ import annotations

import pytest

from pathlib import Path

from .enumeration import _application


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
def lifecycle_host(app):
    from types import SimpleNamespace
    from mobe.core.app.composition import AgentIdentityProjectionView, CorrelatedDomainEvents, HarnessPortClient
    from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor

    actors = []

    def install(start, *, register_actor=None, automatic_restore_allowed=None):
        def registration(*args):
            return SimpleNamespace(close=lambda: None)

        events = CorrelatedDomainEvents()
        actor = HarnessRuntimeActor(SimpleNamespace(start=start), event_sink=events, desired_state=app.desired_state,
                                   automatic_restore_allowed=automatic_restore_allowed,
                                   agent_identity=AgentIdentityProjectionView(app._agent_session_domains))
        app._harnesses = HarnessPortClient(actor, events)
        app._inbox = SimpleNamespace(receive=lambda _: None, has_received=lambda _: False, has_fetched=lambda _: False)
        app._presence = SimpleNamespace(actor_online=lambda _: False, is_blocked=lambda _: False)
        app._start_lifecycle_manager(transport=SimpleNamespace(declare_liveliness=registration, subscribe=registration, declare_queryable=registration),
                                     inbox=app._inbox, local_delivery=SimpleNamespace(register_actor=register_actor or registration), harnesses=app._harnesses)
        actors.append(actor)

    yield install
    app._close()
    for actor in actors:
        actor.close_runtime(15)
