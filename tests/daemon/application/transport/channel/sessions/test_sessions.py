"""Interactive session reads and fences on the daemon, reached as a member.

Decisions:
- S9 removed the legacy ``session.register``/``unregister``/``heartbeat``/
  ``refresh`` methods.  The tests that pinned their own semantics (process
  fence persistence, heartbeat route repair, register/unregister ordering,
  refresh generation, heartbeat-TTL presence) left with them.
- The inbox-mutation supersede fence stays: a member's earlier launch ref is
  retired by the relaunch hook ``_supersede_earlier_member_refs`` (the step
  ``agent.start`` runs after readiness), so every inbox mutation signed with
  it answers ``SESSION_SUPERSEDED``, as a newer register made it answer.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
import pytest
from mobe.core.app.application import DaemonRequestError

from ..support import (
    FakeInbox,
    _close_application_domains as _close_application_domains,
    application,
    official_address,
    pending_message,
    register_member,
)
from tests.support.actor_hosts import new_actor_host
from tests.support.members import bring_member_online


def test_channel_session_registration_and_pending_read_are_daemon_authoritative(
    tmp_path: Path,
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))

    registered = register_member(app)
    address = official_address(app)
    app._inbox.pending = replace(app._inbox.pending, recipient=address)
    result = app.handle(
        "message.pending.list", {"actor": "alice", "sessionRef": "session-1"}
    )

    assert registered == address
    assert result == {
        "ok": True,
        "daemonEpoch": app.epoch,
        "messages": [
            {
                "messageId": "message-1",
                "deliveryId": "message-1",
                "conversationId": "conversation-1",
                "from": "agent:op:node-1:bob",
                    "to": address,
                    "intent": "request",
                    "kind": "message",
                    "summary": None,
                    "bodyBytes": len("durable body".encode()),
                    "origin": {"via": "daemon"},
                }
        ],
    }
    assert app._inbox.fetches == []

    class RecordingTransport:
        def close(self) -> None:
            return None

        def __init__(self) -> None:
            self.puts: list[tuple[str, bytes]] = []

        def put(self, key: str, payload: bytes) -> None:
            self.puts.append((key, payload))

    transport = RecordingTransport()
    app._transport = transport  # type: ignore[assignment]
    from mobe.core.domain.messaging.inbox.tracking.fetch_receipts import FetchReceiptPublisher

    app._fetch_receipt_publisher = FetchReceiptPublisher(transport, actor_host=new_actor_host())

    fetched = app.handle(
        "message.pending.list",
        {"actor": "alice", "sessionRef": "session-1", "fetched": True},
    )
    assert fetched["messages"] == result["messages"]
    assert app._inbox.fetches == [address]
    assert app._fetch_receipt_publisher.close()
    assert transport.puts == [
        ("mobe/v1/fetch-receipt/agent:op:node-1:bob/message-1", b"ack")
    ]

    # The body is no longer a pending-row field; ``message.read_body`` carries
    # it on demand.  Read after the fetch assertions so the receiver-side
    # stamps this read records do not disturb them.
    body = app.handle(
        "message.read_body",
        {"actor": "alice", "sessionRef": "session-1", "messageId": "message-1"},
    )
    assert body["message"] == "durable body"
    assert body["summary"] is None
    assert body["bodyBytes"] == len("durable body".encode())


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
    address = register_member(app, "alice", "old-session")
    app._supersede_earlier_member_refs(address)
    bring_member_online(app, "alice", "new-session", cwd="/work/alice", create=False)
    app._supersede_earlier_member_refs(address)

    with pytest.raises(DaemonRequestError) as failure:
        app.handle(
            method,
            {"actor": "alice", "sessionRef": "old-session", **extra},
        )

    assert failure.value.code == "SESSION_SUPERSEDED"


def test_confirmation_cannot_overwrite_a_concurrent_session_takeover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A confirm paused after ownership lookup must not write session-1."""

    from dataclasses import replace
    from mobe.core.runtime.harness.session_actor import SessionActor
    from mobe.core.runtime.agent.desired_state import DesiredStateStore
    from tests.daemon.sessions.actors.domains.support import (
        ACTOR, _ScriptedAgentCommands, _register, _registered, _wait_until,
    )

    events = []
    commands = _ScriptedAgentCommands(())
    actor = SessionActor(
        DesiredStateStore(tmp_path / "state.json"), daemon_epoch="review",
        event_sink=events.append, agent_commands=commands,
    )
    commands.attach(actor)
    checked = threading.Event()
    release = threading.Event()
    result = []
    real_check = actor._session_projection.still_owned

    def paused_check(*args):
        owned = real_check(*args)
        checked.set()
        assert release.wait(10)
        return owned

    try:
        actor.submit(_register("register", "session-1"))
        _wait_until(lambda: _registered(events, "register"))
        monkeypatch.setattr(actor._session_projection, "still_owned", paused_check)
        worker = threading.Thread(target=lambda: result.append(
            actor.commit_liveness_if_owned(ACTOR, "session-1", lambda confirm: confirm())
        ), daemon=True)
        worker.start()
        assert checked.wait(10)
        actor.submit(replace(_register("takeover", "session-2"), manage_agent=False))
        _wait_until(lambda: _registered(events, "takeover"))
        assert actor.read_session(ACTOR).session_ref == "session-2"
        release.set()
        worker.join(10)
        assert not worker.is_alive()
        assert actor._runtime_projection.confirmed(ACTOR) == "session-2", result
    finally:
        release.set()
        assert actor.drain(2).complete
