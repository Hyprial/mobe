"""Shared doubles for the actor-preserved daemon channel tests.

Decision (S9-A, the legacy ``session.*`` IPC methods are deleted): the
``session.register`` helpers, the raw IPC session request pair, the
real-presence heartbeat wiring and the route-close doubles of the deleted
register/unregister tests went with those methods; ``register_member`` is
how these tests put alice online.
"""

from __future__ import annotations

from dataclasses import replace

import json
import threading
from pathlib import Path

import pytest

import mobe.core.edge.api.ipc.server as ipc_server
from mobe.core.app.daemon_wiring import daemon_dependencies as _deep_module_daemon_dependencies


from mobe.core.app.application import DaemonApplication
from mobe.core.app.correlation.correlation import CompletionReceipt, CorrelationEventRouter
from mobe.core.domain.messaging.inbox import (
    AckResult,
    DeliveryLifecycle,
    InboxMessage,
    InboxAuthorityUnavailable,
    SubmissionResult,
)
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
        return tuple(item for item in self.notices if item.recipient == actor)

    def drain_system_notices(self, actor: str) -> tuple[InboxMessage, ...]:
        notices = self.system_notices(actor)
        self.notices = tuple(item for item in self.notices if item.recipient != actor)
        return notices

    def submit(self, message: InboxMessage, **_link: object) -> SubmissionResult:
        self.submitted.append(message)
        return SubmissionResult(message.message_id, accepted=True)

    def ack(self, actor: str, message_id: str) -> AckResult:
        self.acks.append((actor, message_id))
        return AckResult(message_id, acknowledged=True)

    def outbox_count(self) -> int:
        return 0

    def custody_count(self) -> int:
        return 0


class _RouteRegistration:
    def __init__(self, *, close_failures: int = 0) -> None:
        self.closed = False
        self.close_failures = close_failures
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1
        if self.close_failures:
            self.close_failures -= 1
            raise RuntimeError("injected route close failure")
        self.closed = True


class _RouteTransport:
    def declare_liveliness(self, _key: str) -> _RouteRegistration:
        return _RouteRegistration()

    def declare_queryable(self, _key: str, _handler: object) -> _RouteRegistration:
        return _RouteRegistration()


class _HeldApplicationRoute:
    def __init__(self, router: CorrelationEventRouter, held_route: str) -> None:
        self.router = router
        self.held_route = held_route
        self.block = False
        self.held = threading.Event()
        self.release = threading.Event()

    def publish(self, event: object) -> CompletionReceipt:
        if self.block and getattr(event, "route_id", None) == self.held_route:
            self.held.set()
            if not self.release.is_set():
                return CompletionReceipt.STALE
        return self.router.publish(event)  # type: ignore[arg-type]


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
        return (
            message.conversation_id,
            message.sender,
            message.recipient,
            message.payload,
            message.intent,
            message.lifecycle,
            message.idempotency_key,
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
        sender="agent:bob",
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


def application(tmp_path: Path, inbox: FakeInbox) -> DaemonApplication:
    app = DaemonApplication(
        state_dir=tmp_path,
        socket_path=tmp_path / "daemon.sock",
        node_id="node-1",
        owner="op", user_id=UNIT_USER_ID,
    **_deep_module_daemon_dependencies())
    app._inbox = inbox
    class Providers:
        def status(self) -> tuple[()]:
            return ()

    app._harnesses = Providers()  # type: ignore[assignment]
    app._presence = _StubPresence()  # type: ignore[assignment]
    app._cell_delivery = AdmittingCellDelivery()
    # Explicit premise (wp2.md §4.9 option a): these reply-settlement
    # scenarios are not about links, so a permissive gate keeps agent replies
    # delivering instead of holding on the unbound slot (ruling 54).
    _TEST_APPLICATIONS.append(app)
    return app


_TEST_APPLICATIONS: list[DaemonApplication] = []


@pytest.fixture(autouse=True)
def _close_application_domains():  # type: ignore[no-untyped-def]
    yield
    while _TEST_APPLICATIONS:
        app = _TEST_APPLICATIONS.pop()
        # Protocol stubs own no resources; the real daemon authorities do.
        if not callable(getattr(app._harnesses, "stop", None)):
            app._harnesses = None
        if not callable(getattr(app._runtime, "stop", None)):
            app._runtime = None
        if isinstance(app._inbox, FakeInbox):
            app._inbox = None
        if not callable(getattr(app._transport, "close", None)):
            app._transport = None
        try:
            app._close()
        finally:
            app._close_home_lease()


def register_member(app: DaemonApplication, session_ref: str = "session-1") -> str:
    """Put alice online as a daemon-launched member; return her official address."""

    address = bring_member_online(app, "alice", session_ref, cwd="/work/alice")
    if isinstance(app._inbox, FakeInbox):
        app._inbox.address_rows_to(CANONICAL, address)
    return address


#: Budget for waiting on a state these tests EXPECT to arrive.  ⛔ Not a
#: latency claim: every wait below returns the instant the state lands, so a
#: green run does not get slower when this number grows.  The literals it
#: replaces (2.0 / 1.0) were independent numbers SMALLER than the daemon's own
#: patience, so a loaded box could make the TEST give up while the daemon was
#: still serving normally -- CI tasks 16029 / 16121 / 16150.  One ruler with
#: the product: a local IPC client may go quiet for ``_IPC_CLIENT_IDLE_TIMEOUT``
#: before the daemon stops waiting on it, so neither may a test.
IPC_WAIT_SECONDS = ipc_server._IPC_CLIENT_IDLE_TIMEOUT


class _FakeLivelinessDirectory:
    """A raw zenoh liveliness view that never expires tokens on its own.

    This mirrors production `_ensure_interactive_route`: once `add()` is
    called (standing in for `transport.declare_liveliness`, which the
    application-level tests never exercise -- see `_ensure_interactive_route`'s
    "Unit-level application.handle seams do not start transport" guard), the
    actor stays "online" forever from the raw token's point of view. Only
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
