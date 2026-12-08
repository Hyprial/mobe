"""actor_preserved_daemon_channel: operational lease scenarios.

Decisions (S9-A, the legacy ``session.*`` IPC methods are deleted):
- The channel lease, heartbeat, refresh, registration telemetry and
  ``ps.interactiveSessions`` liveness tests went with ``session.register``,
  ``session.refresh`` and ``session.heartbeat``: only those methods wrote or
  renewed the rows and leases they read.
- The supersede fence on inbox mutations stays: an interactive member's
  relaunch retires its earlier ref (``_supersede_earlier_member_refs``, the
  step ``agent.start`` runs), and the retired ref must answer
  ``SESSION_SUPERSEDED`` on every inbox mutation.
"""

from __future__ import annotations
from pathlib import Path
import pytest
from mobe.core.app.application.actors.sessions.routes import _INTERACTIVE_HEARTBEAT_TTL_SECONDS
from mobe.core.app.application import DaemonRequestError,_LocalPresence

from .support import (
    FakeInbox,
    _FakeLivelinessDirectory,
    _close_application_domains as _close_application_domains,
    application,
    pending_message,
    register_member,
)


def _relaunch_member(app, session_ref: str) -> None:  # type: ignore[no-untyped-def]
    """Launch alice as a member serving ``session_ref``, retiring earlier refs."""

    register_member(app, session_ref)
    app._supersede_earlier_member_refs("alice", session_ref)


@pytest.mark.parametrize(
    ("method", "extra"),
    (
        ("message.pending.list", {}),
        ("message.reply", {"messageId": "message-1", "message": "late"}),
        ("message.ack", {"messageId": "message-1"}),
        ("message.send", {"to": ["agent:bob"], "message": "late"}),
    ),
)
def test_superseded_interactive_session_is_fenced_from_inbox_mutations(
    tmp_path: Path, method: str, extra: dict[str, object]
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    _relaunch_member(app, "old-session")
    _relaunch_member(app, "new-session")

    with pytest.raises(DaemonRequestError) as failure:
        app.handle(
            method,
            {"actor": "alice", "sessionRef": "old-session", **extra},
        )

    # A *different* live session now owns the actor: this is the terminal
    # supersede verdict, distinct from STALE_SESSION (no session registered).
    assert failure.value.code == "SESSION_SUPERSEDED"


def test_targets_preserve_canonical_interactive_actor_uri(tmp_path: Path) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))

    class Presence:
        def online_actors(self) -> tuple[str, ...]:
            return ("agent:owner:host:hq-adjutant",)

    app._presence = Presence()  # type: ignore[assignment]

    result = app.handle("targets", {})

    assert result["targets"] == [
        {
            "targetKind": "agent",
            "targetUri": "agent:owner:host:hq-adjutant",
            "actor": "agent:owner:host:hq-adjutant",
            "status": "online",
            "deliverable": True,
        }
    ]


def test_ps_exposes_unknown_orphan_process_for_operator_retry(
    tmp_path: Path,
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    orphan = {
        "orphanId": "worker:4242:birth",
        "harnessId": "worker",
        "state": "unknown",
        "observed": True,
        "pid": 4242,
        "marker": "birth",
        "gcAttempts": 3,
        "unknownForMs": 61_000,
        "unknownOverThreshold": True,
    }

    class Providers:
        def status(self) -> tuple[()]:
            return ()

        def orphan_status(self) -> tuple[dict[str, object], ...]:
            return (orphan,)

    app._harnesses = Providers()  # type: ignore[assignment]

    assert app.handle("ps", {})["orphanProcesses"] == [orphan]


def test_non_interactive_online_actor_is_not_heartbeat_gated(
    tmp_path: Path,
) -> None:
    """A daemon-managed harness worker or a genuinely remote peer's raw zenoh
    token really does track that other process's own session (see
    `_reconcile_harness_actors`) -- these must keep reporting online exactly
    as before, with no heartbeat required, since they were never the actors
    `_ensure_interactive_route` registers on the daemon's own behalf."""

    app = application(tmp_path, FakeInbox(pending_message()))
    directory = _FakeLivelinessDirectory()
    directory.add("agent:owner:host:remote-peer")
    app._presence = _LocalPresence(  # type: ignore[assignment]
        directory, app.node_id, interactive_liveness=app._interactive_actor_liveness
    )
    clock = {"now": 0.0}
    app._clock = lambda: clock["now"]  # type: ignore[assignment]

    clock["now"] += _INTERACTIVE_HEARTBEAT_TTL_SECONDS * 10

    assert app._presence.actor_online("agent:owner:host:remote-peer") is True
    assert "agent:owner:host:remote-peer" in app._presence.online_actors()
