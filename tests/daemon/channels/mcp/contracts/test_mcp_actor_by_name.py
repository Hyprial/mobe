"""MCP/interactive sessions stop persisting derived actor addresses.

Three fixes, one incident (2026-09-04 production owner switch #352): a daemon
restart moved the interactive sessions to the new owner's address, but the
already-running claude Channel children kept announcing the OLD four-segment
URI they had been launched with, so every fenced call came back
SESSION_SUPERSEDED (a terminal verdict: go quiet, never re-register) and both
sessions lost inbound delivery until they were reopened by hand.

F1  ``mobe agent start claude`` writes the BARE actor name into the mcp-config and
    the channel argv; the daemon mints the canonical URI per call from its own
    current owner/node, so a launch never persists a derived address.
F2  An owner-segment-only relocation of the SAME session_ref is not a
    supersede.  Its test drove the owner migration and was deleted with it
    (L3); a home now keeps one owner, so this module no longer covers F2.
F3  A fetch rejected by the session fence commits nothing: no fetched stamp,
    no sender-outbox retirement, and the row stays pending for whichever
    session actually holds the actor.

Decision (S9-A, the legacy ``session.*`` IPC methods are deleted): the
actor-name rename supersede went with ``session.register``.  F3 runs against
a daemon-launched member: a relaunch serves a new ref and retires the earlier
one (``_supersede_earlier_member_refs``, the step ``agent.start`` runs), so
the old ref is the superseded session and the new ref holds the actor.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication, DaemonRequestError
from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle,
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
    RetryPolicy,
)
from mobe.core.app.daemon_wiring import daemon_dependencies as _deep_module_daemon_dependencies
from tests.support.members import bring_member_online
from tests.support.runtime.cell_delivery import AdmittingCellDelivery
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)

OWNER_A = "owner-a"
OWNER_B = "owner-b"
NODE = "node-1"
ACTOR = "alice"
CANONICAL_A = f"agent:{OWNER_A}:{NODE}:{ACTOR}"
CANONICAL_B = f"agent:{OWNER_B}:{NODE}:{ACTOR}"
SESSION_REF = "session-1"
SENDER = "channel:lark:test-app"


# --------------------------------------------------------------------------- #
# Daemon harness: a real InboxService over a real sqlite file, the same three
# process doubles the in-tree carrier-contract tests install.
# --------------------------------------------------------------------------- #
class _KeepOutboxTransport(MemoryDeliveryTransport):
    "Deliver into the recipient inbox but keep the sender's outbox hold.\n\n    Same double as tests/daemon/harnesses/interactive/test_interactive_session_fetch_contract.py\n    (CommitWithoutReceiptTransport): retirement then becomes an observable the\n    fetch boundary owns, which is exactly what F3 asserts.\n    "

    def __init__(self) -> None:
        super().__init__()
        self.service: InboxService | None = None

    def is_online(self, recipient: str) -> bool:
        return True

    def deliver(self, message: InboxMessage) -> bool:
        assert self.service is not None
        # Wall-clock now: reads hide rows past their TTL by the wall clock.
        self.service.receive(message, now_ms=time.time_ns() // 1_000_000)
        # Keep the original request in the reproduced split inbox/outbox state.
        return message.intent == "reply"


class _NoWorkers:
    def status(self) -> tuple[()]:
        return ()


class _EmptyPresence:
    def actor_online(self, actor: str) -> bool:
        return False

    def online_actors(self) -> tuple[str, ...]:
        return ()

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()


class DaemonRig:
    """One daemon generation over a state dir, with a real durable inbox."""

    def __init__(self, root: Path, *, owner: str) -> None:
        self.root = root
        self.state = root / "state"
        self.state.mkdir(parents=True, exist_ok=True)
        self.home = root / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.app = DaemonApplication(
            state_dir=self.state,
            socket_path=self.state / "daemon.sock",
            node_id=NODE,
            owner=owner,
            mobe_home=self.home,
        **_deep_module_daemon_dependencies())
        self.app._harnesses = _NoWorkers()  # type: ignore[assignment]
        self.app._presence = _EmptyPresence()  # type: ignore[assignment]
        self.app._cell_delivery = AdmittingCellDelivery()

    def attach_inbox(self, inbox: InboxService) -> None:
        self.app._inbox = inbox  # type: ignore[assignment]

    def launch_member(self, name: str, session_ref: str) -> str:
        """Launch member ``name`` serving ``session_ref``; earlier refs retire."""

        bring_member_online(self.app, name, session_ref, cwd="/work")
        self.app._supersede_earlier_member_refs(name, session_ref)
        return self.app.agents.require(name).uri

    def fetch(self, actor: str, session_ref: str) -> Any:
        return self.app.handle(
            "message.pending.list",
            {"actor": actor, "sessionRef": session_ref, "fetched": True},
        )

    def close(self) -> None:
        self.app._agent_session_domains.close()
        self.app.agents.close()


def _inbox_service(root: Path) -> tuple[InboxService, _KeepOutboxTransport]:
    transport = _KeepOutboxTransport()
    inbox = InboxService(
        root / "state" / "inbox.sqlite3",
        transport,
        retry_policy=RetryPolicy(),
        interactive_recipient=lambda recipient: recipient.startswith("agent:"),
    )
    transport.service = inbox
    return inbox, transport


def _pending_message(message_id: str, recipient: str) -> InboxMessage:
    return InboxMessage(
        message_id=message_id,
        conversation_id="conversation-1",
        sender=SENDER,
        recipient=recipient,
        payload=json.dumps({"message": f"body of {message_id}"}).encode(),
        intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=time.time_ns() // 1_000_000,
    )


@pytest.fixture()
def inbox(tmp_path: Path) -> InboxService:
    service = _inbox_service(tmp_path)
    yield service
    service.close()


def _delivered(
    inbox: InboxService, transport: _KeepOutboxTransport, message_id: str, recipient: str
) -> None:
    message = _pending_message(message_id, recipient)
    assert inbox.submit(message, now_ms=message.created_at_ms).queued
    assert transport.deliver(message) is False  # request keeps the outbox hold


# --------------------------------------------------------------------------- #
# F1: the launch persists the bare name, never a derived URI
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# F3: a rejected (or unfenced) fetch commits nothing
# --------------------------------------------------------------------------- #
def test_superseded_fetch_commits_nothing_and_the_holder_takes_the_message(
    tmp_path: Path,
) -> None:
    """The spec's F3 scenario: old session's fetch is rejected -> no fetched
    record, no outbox retirement, the row stays pending, and the session that
    holds the actor fetches the SAME message_id afterwards."""

    inbox, transport = _inbox_service(tmp_path)
    gen = DaemonRig(tmp_path, owner=OWNER_A)
    gen.attach_inbox(inbox)
    try:
        gen.launch_member(ACTOR, "session-old")
        gen.launch_member(ACTOR, "session-new")
        address = gen.app.agents.get(ACTOR).uri
        _delivered(inbox, transport, "m1", address)
        assert inbox.outbox_count() == 1

        with pytest.raises(DaemonRequestError) as rejected:
            gen.fetch(ACTOR, "session-old")
        assert rejected.value.code == "SESSION_SUPERSEDED"

        # Nothing was committed by the rejected fetch.
        assert inbox.has_fetched("m1") is False
        assert [m.message_id for m in inbox.pending_messages(address)] == ["m1"]
        assert inbox.outbox_count() == 1

        # The holder of the actor retrieves the same row.
        fetched = gen.fetch(ACTOR, "session-new")
        assert [item["messageId"] for item in fetched["messages"]] == ["m1"]
        assert inbox.has_fetched("m1") is True
        assert inbox.outbox_count() == 0
    finally:
        gen.close()
        inbox.close()


def test_unfenced_explicit_fetch_is_rejected_without_committing(
    tmp_path: Path,
) -> None:
    """``fetched=true`` without the session fence must not commit a fetch.

    The explicit-fetch marker belongs to the session-carrier contract; a caller
    that signs no sessionRef owns no inbox custody, so committing its fetch
    would consume another session's delivery from outside any ownership check.
    RED before F3: the daemon happily stamped ``fetched`` and retired the
    sender's outbox for an unfenced caller.
    """

    inbox, transport = _inbox_service(tmp_path)
    gen = DaemonRig(tmp_path, owner=OWNER_A)
    gen.attach_inbox(inbox)
    try:
        gen.launch_member(ACTOR, SESSION_REF)
        address = gen.app.agents.get(ACTOR).uri
        _delivered(inbox, transport, "m1", address)

        with pytest.raises(DaemonRequestError) as rejected:
            gen.app.handle(
                "message.pending.list",
                {"actor": CANONICAL_A, "fetched": True},
            )
        assert rejected.value.code == "STALE_SESSION"

        assert inbox.has_fetched("m1") is False
        assert inbox.outbox_count() == 1
        assert [m.message_id for m in inbox.pending_messages(address)] == ["m1"]

        # The fenced carrier still takes the same row afterwards.
        fetched = gen.fetch(ACTOR, SESSION_REF)
        assert [item["messageId"] for item in fetched["messages"]] == ["m1"]
    finally:
        gen.close()
        inbox.close()
