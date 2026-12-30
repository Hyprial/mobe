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
- A member's worker ref is its native session ref, so ``agent.start`` with an
  older ``sessionRef`` resumes that launch: the resumed ref signs again (it is
  never refused while its carrier starts) and the launch it replaced is
  superseded.  The launcher double reuses ``spec.session_ref`` as production
  does and needs a real pi transcript for the resume gate.
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication, DaemonRequestError
from mobe.core.app.composition import (
    AgentIdentityProjectionView,
    CorrelatedDomainEvents,
    HarnessPortClient,
)
from mobe.core.edge.adapters.harness.pi.session import pi_session_id
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from mobe.kernel import HarnessLaunchSpec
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
from tests.support.members.model_binding import (
    MODEL,
    bind_launch,
    bound_session_root,
    configure_cells,
    write_bound_session,
)
from tests.support.runtime.environment import UNIT_USER_ID


class _ChannelLauncher:
    def __init__(self) -> None:
        self.refs: list[str] = []
        self.on_start = None

    def start(self, spec) -> _Process:
        if self.on_start is not None:
            self.on_start(spec)
        ref = spec.session_ref or f"member-ref-{len(self.refs) + 1}"
        self.refs.append(ref)
        process = _Process()
        process.session_ref = ref  # type: ignore[attr-defined]
        process.worker_channel = SimpleNamespace(session_ref=ref)  # type: ignore[attr-defined]
        return process


@pytest.fixture
def launcher() -> _ChannelLauncher:
    return _ChannelLauncher()


@pytest.fixture
def interactive_address(harness, launcher, monkeypatch, tmp_path) -> str:
    app, *_ = harness
    app.user_id = UNIT_USER_ID
    assert configure_cells(app, monkeypatch) is not None
    binary = tmp_path / ("pi.exe" if os.name == "nt" else "pi")
    binary.touch(mode=0o700)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    events = CorrelatedDomainEvents()
    runtime = HarnessRuntimeActor(
        launcher, event_sink=events, desired_state=app.desired_state,
        agent_identity=AgentIdentityProjectionView(app._agent_session_domains),
    actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    (tmp_path / "workspace").mkdir()
    app._harnesses = HarnessPortClient(runtime, events)
    app._start_lifecycle_manager(
        transport=_Transport(), inbox=app._inbox,
        local_delivery=_LocalDelivery(), harnesses=app._harnesses,
    )
    return _start_member(app, tmp_path)


def _start_member(app: DaemonApplication, tmp_path, **extra: str) -> str:
    started = app.handle("agent.start", {
        "name": PI_NAME, "harness": "pi",
        "cwd": str(tmp_path / "workspace"), "model": MODEL,
        **extra,
    })
    assert started["running"]
    return app.agents.require(PI_NAME).uri


def _destroy_member(app: DaemonApplication) -> None:
    from tests.identity.agents.registry.entity.support import enable_routines

    enable_routines(app, app.state_dir)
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


def _write_pi_transcript(app: DaemonApplication, session_ref: str, cwd: Path) -> None:
    """Pi records the folder of a session and continues it only there."""

    root = Path(app.mobe_home) / "agents" / PI_NAME / "state" / "pi"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.chmod(0o700)
    session_id = pi_session_id(session_ref)
    (root / f"2026-12-08_{session_id}.jsonl").write_text(
        json.dumps({"type": "session", "id": session_id, "cwd": str(cwd.resolve())}) + "\n", encoding="utf-8"
    )


def test_resuming_an_older_launch_supersedes_the_newer_one(
    harness, launcher: _ChannelLauncher, interactive_address: str, tmp_path
) -> None:
    app, *_ = harness
    ref_a = _member_ref(app, interactive_address)
    app.handle("agent.stop", {"name": PI_NAME})
    _start_member(app, tmp_path)
    ref_b = _member_ref(app, interactive_address)
    app.handle("agent.stop", {"name": PI_NAME})
    with pytest.raises(DaemonRequestError) as cleared:
        _start_member(app, tmp_path, sessionRef=ref_a)
    assert cleared.value.code == "MODEL_RESUME_MISMATCH"
    assert not app.desired_state.load().harnesses
    row = bind_launch(
        app,
        HarnessLaunchSpec(
            "pi", PI_NAME, False, cwd=str(tmp_path / "workspace"),
            session_ref=ref_a, status="stopped",
        ),
    )
    app.desired_state.upsert_harness(row)
    write_bound_session(bound_session_root(app, row), "pi", ref_a, tmp_path / "workspace")
    retired_at_launch: list[bool] = []
    launcher.on_start = lambda spec: retired_at_launch.append(
        app.agents.is_session_ref_retired(interactive_address, spec.session_ref)
    )

    resumed = _start_member(app, tmp_path, sessionRef=ref_a)

    assert resumed == interactive_address and ref_b != ref_a
    assert _member_ref(app, resumed) == ref_a
    assert _send(app, resumed, ref_a)["ok"] is True
    refusal = _refused(app, resumed, ref_b)
    assert refusal.code == "SESSION_SUPERSEDED"
    assert "destroyed" not in str(refusal)
    assert retired_at_launch == [False]
    app._supersede_earlier_member_refs(resumed)
    assert _send(app, resumed, ref_a)["ok"] is True
    assert _refused(app, resumed, "never-issued-ref").code == "STALE_SESSION"
