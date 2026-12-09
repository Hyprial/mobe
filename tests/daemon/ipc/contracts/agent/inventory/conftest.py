"""Shared fixtures for the agent error-enumeration tests.

Decision record (S4 merge, 2026-12-03)
- ``pinned_binary`` moved here from ``test_start_inventory.py``: the unified
  member start tests joined this directory and use the same fixture, and a
  fixture defined twice would let the two files fake a different PATH.
- Provider retirement (2026-12-09): ``app`` names a user so the cell runtime
  composes and a member can be bound before it starts.
- Credential-method retirement (2026-12-09): a bound member is a cell
  member, and the cell reconciler verifies its launch policy from the
  worker's ready frame.  ``managed_lifecycle`` therefore answers that
  handshake for every stand-in process the way the production worker
  channel does (``member_launch_policy`` at launch, the ready frame's
  ``authority``, ``record_launch_process``); without it a bound claude
  member is stopped and relaunched on every reconcile pass.
"""

from __future__ import annotations

import pytest

from contextlib import ExitStack, contextmanager
from pathlib import Path

from mobe.core.app.composition.cells import close_cell_runtime
from tests.support.runtime.environment import UNIT_USER_ID

from .enumeration import _application


@pytest.fixture
def app():
    import tempfile

    with tempfile.TemporaryDirectory(prefix="mobe-stop-inventory-") as directory:
        application = _application(Path(directory), user_id=UNIT_USER_ID)
        try:
            yield application
        finally:
            close_cell_runtime(application)
            application._close()
            application._close_home_lease()


@pytest.fixture
def pinned_binary(monkeypatch):
    import shutil as shutil_module

    monkeypatch.setattr(shutil_module, "which", lambda name: f"/fake/bin/{name}")


def _acknowledging(app, start):
    """Launch through *start* and answer the policy handshake like the production worker."""

    from mobe.core.app.composition.cells.reconcile import member_launch_policy
    from mobe.core.domain.cells.reconcile.policy import policy_digest, protocol_version

    def launch(spec):
        policy = member_launch_policy(app, spec)
        process = start(spec)
        ready = {"type": "ready"}
        if policy is not None:
            options = dict(policy.launch_options)
            ready["authority"] = {
                "enabled": True,
                "protocol": protocol_version(),
                "policyDigest": policy_digest(
                    harness=spec.harness, headless=spec.headless,
                    allow=list(options.get("allowedTools", [])),
                    deny=list(options.get("disallowedTools", [])),
                ),
                "version": policy.version,
            }
        process.last_ready = ready
        app._cell_member_policies.record_launch_process(spec, process)
        return process

    return launch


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
        actor = HarnessRuntimeActor(SimpleNamespace(start=_acknowledging(app, start)), event_sink=events, desired_state=app.desired_state,
                                   automatic_restore_allowed=automatic_restore_allowed,
                                   agent_identity=AgentIdentityProjectionView(app._agent_session_domains))
        app._harnesses = HarnessPortClient(actor, events)
        app._inbox = SimpleNamespace(receive=lambda _: None, has_received=lambda _: False, has_fetched=lambda _: False)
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
