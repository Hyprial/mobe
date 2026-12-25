"""Shared builders for the channel application tests.

Decisions:
- S9 (layer 4): the IPC session-request probes (``_ipc_session_request``,
  ``_finish_ipc_request``, ``_RouteLockProbe``, ``IPC_WAIT_SECONDS``,
  ``ROUTE_PROGRESS_SECONDS``) and the connector-liveness registration
  helpers (``_wire_real_presence``, ``_register_channel_session``) served
  only tests of the removed ``session.*`` methods and were deleted with them.
- ``register`` and ``register_actor`` called the removed
  ``session.register``; they were deleted once ``summary/test_read_body.py``
  moved to ``register_member``.  Every channel test puts an agent online
  through ``register_member``.
"""

from __future__ import annotations

from dataclasses import replace

import json
from pathlib import Path

import pytest

from mobe.core.app.application import (
    DaemonApplication,
)
from mobe.core.domain.messaging.inbox import (
    AckResult,
    DeliveryLifecycle,
    InboxMessage,
    InboxAuthorityUnavailable,
    InboxService,
    MemoryDeliveryTransport,
    SubmissionResult,
)


from mobe.core.app.daemon_wiring import daemon_dependencies as _app_injections
from tests.support.members import bring_member_online
from tests.support.runtime.cell_delivery import AdmittingCellDelivery

from tests.support.runtime.environment import UNIT_USER_ID

CANONICAL = "agent:op:node-1:alice"


def official_address(app: DaemonApplication, name: str = "alice") -> str:
    """The address registered local agent ``name`` is reached at: its record's URI.

    Once id-form minting is on this is the agent's ``a.`` id URI, not the
    name URI ``CANONICAL`` spells.  No agent reads rows at ``CANONICAL``, so
    ``register_member`` moves the ``FakeInbox`` rows queued there to this address.
    """

    agent = app.agents.get(name)
    assert agent is not None, f"no agent record for {name!r}"
    return agent.uri


class FakeInbox:
    def shutdown(self) -> None:
        return None

    def address_rows_to(self, old: str, new: str) -> None:
        """Queue the rows held at ``old`` at ``new`` (the agent's official address)."""

        if self.pending.recipient == old:
            self.pending = replace(self.pending, recipient=new)
        self.notices = tuple(
            replace(item, recipient=new) if item.recipient == old else item
            for item in self.notices
        )

    def __init__(
        self, pending: InboxMessage, notices: tuple[InboxMessage, ...] = ()
    ) -> None:
        self.pending = pending
        self.notices = notices
        self.submitted: list[InboxMessage] = []
        self.acks: list[tuple[str, str]] = []
        self.fetches: list[str] = []

    def pending_messages(self, actor: str):  # type: ignore[no-untyped-def]
        return (self.pending,) if actor == self.pending.recipient else ()

    def prune_inbox(self):  # type: ignore[no-untyped-def]
        return []

    def pending_all(self):  # type: ignore[no-untyped-def]
        return (self.pending,)

    def fetch_pending(
        self, actor: str, *, now_ms=None, only=None  # type: ignore[no-untyped-def]
    ):  # type: ignore[no-untyped-def]
        self.fetches.append(actor)
        messages = self.pending_messages(actor)
        if only is None:
            return messages
        return tuple(item for item in messages if item.message_id in only)

    def system_notices(self, actor: str) -> tuple[InboxMessage, ...]:
        # Non-destructive by contract: list/wait are doorbells, and only the
        # per-id ack (or the batch read) may consume a notice.
        return tuple(item for item in self.notices if item.recipient == actor)

    def dismiss_system_notice(self, message_id: str, *, recipient=None) -> bool:
        matching = [
            item
            for item in self.notices
            if item.message_id == message_id
            and (recipient is None or item.recipient == recipient)
        ]
        if not matching:
            return False
        self.notices = tuple(
            item for item in self.notices if item.message_id != message_id
        )
        return True

    def drain_system_notices(self, actor: str) -> tuple[InboxMessage, ...]:
        notices = tuple(item for item in self.notices if item.recipient == actor)
        self.notices = tuple(item for item in self.notices if item.recipient != actor)
        return notices

    def submit(self, message: InboxMessage, **_link: object) -> SubmissionResult:
        self.submitted.append(message)
        return SubmissionResult(message.message_id, accepted=True)

    def ack(self, actor: str, message_id: str) -> AckResult:
        self.acks.append((actor, message_id))
        return AckResult(message_id, acknowledged=True)

    def discard_retries(self, *, owner: str, machine: str, name: str, display: str, agent_id: str) -> None:
        return None

    def outbox_count(self) -> int:
        return 0

    def custody_count(self) -> int:
        return 0


class DurableReplyInbox(FakeInbox):
    """Model one durable reply receipt surviving inbound acknowledgement."""

    def __init__(self, pending: InboxMessage) -> None:
        super().__init__(pending)
        self.visible = True
        self.receipt: SubmissionResult | None = None

    def pending_messages(self, actor: str):  # type: ignore[no-untyped-def]
        if not self.visible:
            return ()
        return super().pending_messages(actor)

    def harness_failure_original(self, message_id: str) -> InboxMessage | None:
        return self.pending if self.pending.message_id == message_id else None

    def reply_submission_result(self, message_id: str) -> SubmissionResult | None:
        if self.receipt is None or self.receipt.message_id != message_id:
            return None
        return self.receipt

    @staticmethod
    def _command_identity(message: InboxMessage) -> tuple[object, ...]:
        # The daemon authority keys a submission receipt by a digest that
        # includes the summary (WP3): a retry with a different summary is a
        # different command and must conflict, exactly like a different body.
        return (
            message.conversation_id,
            message.sender,
            message.recipient,
            message.payload,
            message.intent,
            message.lifecycle,
            message.idempotency_key,
            message.summary,
        )

    def submit(self, message: InboxMessage, **_link: object) -> SubmissionResult:
        if not self.submitted:
            self.submitted.append(message)
            self.receipt = SubmissionResult(message.message_id, True, queued=True)
            return self.receipt
        if self._command_identity(message) != self._command_identity(self.submitted[0]):
            raise InboxAuthorityUnavailable(
                "SUBMISSION_RECEIPT_CONFLICT: correlation_id is already "
                "settled for a different inbox command"
            )
        assert self.receipt is not None
        return self.receipt

    def settle(self, *, accepted: bool, code: str | None = None) -> None:
        assert self.receipt is not None
        self.receipt = SubmissionResult(
            self.receipt.message_id,
            accepted,
            queued=False,
            code=code,
        )
        self.visible = False
        if accepted:
            self.acks.append((self.pending.recipient, self.pending.message_id))


def pending_message() -> InboxMessage:
    return InboxMessage(
        message_id="message-1",
        conversation_id="conversation-1",
        sender="agent:op:node-1:bob",
        recipient=CANONICAL,
        payload=json.dumps({"message": "durable body"}).encode(),
        intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=1,
    )


def system_notice() -> InboxMessage:
    return InboxMessage(
        message_id="notice-1",
        conversation_id="conversation-1",
        sender="system:mobe:node-1",
        recipient=CANONICAL,
        payload=json.dumps(
            {
                "message": "System notice: delivery failed for message original-1; "
                "reason=TARGET_NOT_FOUND.",
                "originalMessageId": "original-1",
                "reason": "TARGET_NOT_FOUND",
                "systemNotice": True,
            }
        ).encode(),
        intent="system",
        lifecycle=DeliveryLifecycle.ONLINE_ONLY,
        created_at_ms=2,
    )


class LoopbackTransport(MemoryDeliveryTransport):
    """A real inbox on this node receives every message that is delivered."""

    def __init__(self) -> None:
        super().__init__()
        self.service: InboxService | None = None

    def is_online(self, recipient: str) -> bool:
        return True

    def deliver(self, message: InboxMessage) -> bool:
        assert self.service is not None
        return self.service.receive(message).acknowledged


def durable_application(
    tmp_path: Path, *, actors: tuple[str, ...] = ("driver", "reader")
) -> DaemonApplication:
    """A DaemonApplication wired to a real SQLite InboxService.

    The pending/read paths under test stamp rows, retire sender receipts and
    publish receipts, so a state dummy cannot stand in for the inbox.  Every
    home, socket and database stays under ``tmp_path``.
    """

    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    app = DaemonApplication(
        state_dir=state_dir,
        socket_path=state_dir / "daemon.sock",
        node_id="node-1",
        owner="op", user_id=UNIT_USER_ID,
        **_app_injections(),
    )
    transport = LoopbackTransport()
    inbox = InboxService(tmp_path / "inbox.sqlite3", transport)
    transport.service = inbox
    app._inbox = inbox  # type: ignore[assignment]
    app._harnesses = Providers()  # type: ignore[assignment]
    app._presence = _StubPresence()  # type: ignore[assignment]
    app._cell_delivery = AdmittingCellDelivery()
    _TEST_APPLICATIONS.append(app)
    _TEST_INBOXES.append(inbox)
    for name in actors:
        if app.agents.get(name) is None:
            app.handle("agent.create", {"name": name})
    return app


class Providers:
    drain_complete = True

    def stop(self) -> None:
        return None

    def status(self) -> tuple[()]:
        return ()


class _StubPresence:
    """Dumb presence double: every actor is unconditionally online.

    Most tests in this module only care that `ps`/`targets` expose whatever
    is registered, not about heartbeat-expiry semantics -- that real
    liveness-gating behavior (dead connector -> offline) is covered
    separately below against the real `_LocalPresence`.
    """

    def actor_online(self, actor: str) -> bool:
        return True

    def online_actors(self) -> tuple[str, ...]:
        return ()

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()




def application(
    tmp_path: Path, inbox: FakeInbox
) -> DaemonApplication:
    app = DaemonApplication(
        state_dir=tmp_path,
        socket_path=tmp_path / "daemon.sock",
        node_id="node-1",
        owner="op", user_id=UNIT_USER_ID,
        **_app_injections(),
    )
    app._inbox = inbox
    app._harnesses = Providers()  # type: ignore[assignment]
    app._presence = _StubPresence()  # type: ignore[assignment]
    app._cell_delivery = AdmittingCellDelivery()
    from tests.identity.agents.registry.entity.support import enable_routines

    enable_routines(app, tmp_path)
    _TEST_APPLICATIONS.append(app)
    return app


_TEST_APPLICATIONS: list[DaemonApplication] = []
_TEST_INBOXES: list[InboxService] = []


@pytest.fixture(autouse=True)
def _close_application_domains():  # type: ignore[no-untyped-def]
    yield
    while _TEST_APPLICATIONS:
        app = _TEST_APPLICATIONS.pop()
        app._close()
        app._close_home_lease()
    while _TEST_INBOXES:
        inbox = _TEST_INBOXES.pop()
        try:
            inbox.close()
        except Exception:  # noqa: BLE001 - teardown must not mask the test
            pass


def register_member(
    app: DaemonApplication, name: str = "alice", session_ref: str = "session-1"
) -> str:
    """Put ``name`` online as a daemon-launched member and return its address.

    Rows a ``FakeInbox`` queued at the name URI move to the member's official
    address.
    """

    address = bring_member_online(app, name, session_ref, cwd=f"/work/{name}")
    if isinstance(app._inbox, FakeInbox):
        app._inbox.address_rows_to(f"agent:op:node-1:{name}", official_address(app, name))
    return address


class _FakeLivelinessDirectory:
    """A raw zenoh liveliness view that never expires tokens on its own.

    Once `add()` is called (standing in for `transport.declare_liveliness`,
    which the application-level tests never exercise: unit-level
    `application.handle` seams do not start transport), the actor stays
    "online" forever from the raw token's point of view. Only
    `_LocalPresence.interactive_liveness` can tell a dead connector apart
    from a live one on top of this.
    """

    def __init__(self) -> None:
        self._tokens: set[str] = set()

    def add(self, actor: str) -> None:
        self._tokens.add(actor)

    def actor_online(self, actor: str) -> bool:
        return actor in self._tokens

    def online_actors(self) -> tuple[str, ...]:
        return tuple(sorted(self._tokens))

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()


# Shared builders/data and fixture registrations used by the focused modules.
__all__ = [
    'CANONICAL',
    'DurableReplyInbox',
    'FakeInbox',
    'LoopbackTransport',
    'Providers',
    '_FakeLivelinessDirectory',
    '_StubPresence',
    '_TEST_APPLICATIONS',
    '_close_application_domains',
    'application',
    'official_address',
    'durable_application',
    'pending_message',
    'register_member',
    'system_notice',
]
