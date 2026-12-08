"""A retired member session ref stays terminal on the message path.

Decisions:
- With the legacy ``session.*`` methods gone, an interactive member signs
  ``message.send`` with the sessionRef of its daemon launch; the daemon
  authenticates it through ``_worker_session_ref`` (the harness projection),
  never through an ``interactive_sessions`` row.
- The member is started the way the daemon does it: ``agent.start`` through
  the durable lifecycle manager and the harness runtime actor.  The launcher
  double's process carries a worker channel, the object the runtime reads the
  member's ref from; each launch mints a new ref.
- A destroyed member's own ``a.`` id is also refused by the dead-address
  check, so the recreate case carries the retirement fence alone: the old
  ref signed at the name, or at the new incarnation's address, is still
  ``SESSION_SUPERSEDED``; without the retirement it would only be stale.
- The production supersede is the destroy path: ``agent.destroy.preview`` then
  ``agent.destroy`` run the session-route ``RETIRE`` step, which retires every
  ref of the incarnation including the member's worker ref.  The old ref must
  then answer ``SESSION_SUPERSEDED`` (a carrier goes quiet), not
  ``STALE_SESSION`` (a carrier would retry).
- A ref the daemon never issued for a live member answers ``STALE_SESSION``.
- A relaunch supersedes the earlier launch the way the legacy last-writer-wins
  register did: after ``agent.stop`` and a new ``agent.start`` the old ref is
  ``SESSION_SUPERSEDED`` without naming a destroy, the new ref signs, and a
  bogus ref stays ``STALE_SESSION``.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication, DaemonRequestError
from mobe.core.app.composition import (
    AgentIdentityProjectionView,
    CorrelatedDomainEvents,
    HarnessPortClient,
)
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from tests.daemon.dispatch.without.test_dispatch_without_pac import (
    DRIVER,
    PI_NAME,
    _register_driver,
)
from tests.daemon.dispatch.without.test_dispatch_without_pac import harness as harness
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.daemon.lifecycle.restart.test_lifecycle_restart_compensation import (
    _LocalDelivery,
    _Transport,
)


class _ChannelLauncher:
    def __init__(self) -> None:
        self.refs: list[str] = []

    def start(self, _spec: object) -> _Process:
        ref = f"member-ref-{len(self.refs) + 1}"
        self.refs.append(ref)
        process = _Process()
        process.worker_channel = SimpleNamespace(session_ref=ref)  # type: ignore[attr-defined]
        return process


@pytest.fixture
def interactive_address(harness, monkeypatch, tmp_path) -> str:
    app, *_ = harness
    binary = tmp_path / ("pi.exe" if os.name == "nt" else "pi")
    binary.touch(mode=0o700)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    events = CorrelatedDomainEvents()
    runtime = HarnessRuntimeActor(
        _ChannelLauncher(), event_sink=events, desired_state=app.desired_state,
        agent_identity=AgentIdentityProjectionView(app._agent_session_domains),
    )
    (tmp_path / "workspace").mkdir()
    app._harnesses = HarnessPortClient(runtime, events)
    app._start_lifecycle_manager(
        transport=_Transport(), inbox=app._inbox,
        local_delivery=_LocalDelivery(), harnesses=app._harnesses,
    )
    return _start_member(app, tmp_path)


def _start_member(app: DaemonApplication, tmp_path) -> str:
    started = app.handle("agent.start", {
        "name": PI_NAME, "harness": "pi", "mode": "interactive",
        "cwd": str(tmp_path / "workspace"), "provider": "kimi-coding", "model": "k3",
    })
    assert started["running"]
    return app.agents.require(PI_NAME).uri


def _destroy_member(app: DaemonApplication) -> None:
    preview = app.handle("agent.destroy.preview", {"name": PI_NAME})
    destroyed = app.handle("agent.destroy", {"operationId": preview["operationId"]})
    assert destroyed["destroyed"] is True


def _recipient(app: DaemonApplication) -> str:
    _register_driver(app)
    address = app.agents.require(DRIVER).uri
    app._inbox._transport.online.add(address)
    return address


def _send(app: DaemonApplication, actor: str, session_ref: str) -> dict:
    return app.handle(
        "message.send",
        {
            "actor": actor,
            "sessionRef": session_ref,
            "to": [_recipient(app)],
            "summary": "member send",
            "message": "member send",
        },
    )


def _refused(app: DaemonApplication, actor: str, session_ref: str) -> DaemonRequestError:
    with pytest.raises(DaemonRequestError) as refused:
        _send(app, actor, session_ref)
    return refused.value


def _member_ref(app: DaemonApplication, actor: str) -> str:
    ref = app._worker_session_ref(actor)
    assert isinstance(ref, str) and ref
    return ref


def test_a_destroyed_members_ref_is_superseded_on_message_send(
    harness, interactive_address: str
) -> None:
    app, *_ = harness
    ref = _member_ref(app, interactive_address)
    assert _send(app, interactive_address, ref)["ok"] is True

    _destroy_member(app)

    refusal = _refused(app, interactive_address, ref)
    assert refusal.code == "SESSION_SUPERSEDED"
    assert app.agents.is_session_ref_retired(interactive_address, ref) is True


def test_a_never_issued_ref_is_stale_for_a_live_member(
    harness, interactive_address: str
) -> None:
    app, *_ = harness
    ref = _member_ref(app, interactive_address)

    refusal = _refused(app, interactive_address, "never-issued-ref")

    assert refusal.code == "STALE_SESSION"
    assert ref not in str(refusal)


def test_a_retired_ref_cannot_sign_for_the_recreated_member(
    harness, interactive_address: str, tmp_path
) -> None:
    app, *_ = harness
    old_ref = _member_ref(app, interactive_address)
    _destroy_member(app)

    recreated = _start_member(app, tmp_path)
    new_ref = _member_ref(app, recreated)

    assert recreated != interactive_address and new_ref != old_ref
    assert _send(app, recreated, new_ref)["ok"] is True
    assert _refused(app, PI_NAME, old_ref).code == "SESSION_SUPERSEDED"
    assert _refused(app, recreated, old_ref).code == "SESSION_SUPERSEDED"


def test_a_relaunched_members_old_ref_is_superseded(
    harness, interactive_address: str, tmp_path
) -> None:
    app, *_ = harness
    old_ref = _member_ref(app, interactive_address)
    app.handle("agent.stop", {"name": PI_NAME})

    relaunched = _start_member(app, tmp_path)
    new_ref = _member_ref(app, relaunched)

    assert relaunched == interactive_address and new_ref != old_ref
    refusal = _refused(app, relaunched, old_ref)
    assert refusal.code == "SESSION_SUPERSEDED"
    assert "destroyed" not in str(refusal)
    assert _send(app, relaunched, new_ref)["ok"] is True
    assert _refused(app, relaunched, "never-issued-ref").code == "STALE_SESSION"
