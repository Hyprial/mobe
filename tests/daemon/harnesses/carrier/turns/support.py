"""Shared fixtures for the interactive carrier turn tests.

A real ``DaemonApplication`` (the WP7 reply-reminder assembly), a real inbox,
a fake daemon clock and a recording daemon-level lane.

Decisions:
- S9 (layer 4): moved here from ``test_turn_reports.py`` once every test in
  that file was deleted with the removed ``session.turn.started``/``ended``
  reports and ``session.register`` (fence, idempotency, Stop pulse, failed
  status, reply-reminder windows, K8 runtime neutrality); its
  ``_TurnApp.register``/``started``/``ended``/``seed_request`` went with
  them.  The daemon-stamped turn sequence is still pinned through
  ``DaemonHookService.observe_carrier_turn`` in ``test_turn_seq.py``.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.wiring.reply_reminder_hooks import (
    wire_reply_reminder_hooks,
)
from mobe.core.app.hooks import DaemonHookService
from mobe.core.domain.messaging.inbox import InboxMessage
from mobe.core.domain.messaging.inbox.service import InboxService
from mobe.kernel import HookBus, canonical_agent_uri
from mobe.core.app.daemon_wiring import daemon_dependencies as _daemon_dependencies
from tests.support.runtime.cell_delivery import AdmittingCellDelivery

NODE = "wp5a-turns"
OWNER = "wp5a-owner"
A_NAME = "carrier-a"
A_URI = canonical_agent_uri(OWNER, NODE, A_NAME)
X_URI = canonical_agent_uri(OWNER, NODE, "peer-x")


class _LoopbackTransport:
    def __init__(self) -> None:
        self.service: InboxService | None = None

    def bind(self, service: InboxService) -> None:
        self.service = service

    def is_online(self, recipient: str) -> bool:
        return True

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()

    def deliver(self, message: InboxMessage) -> bool:
        assert self.service is not None
        self.service.receive(message)
        return self.service.has_received(message.message_id)

    def transfer_custody(self, mailbox: str, message: InboxMessage) -> bool:
        return False


class _Recorder:
    """A daemon-level consumer lane that records every observed event."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.events: list[dict[str, Any]] = []

    def observe(self, event: Any) -> None:
        with self.lock:
            self.events.append(
                {
                    "event": event.event,
                    "seq": event.seq,
                    "source": event.source,
                    "actor": event.actor,
                    "payload": dict(event.payload),
                }
            )

    def of(self, event: str) -> list[dict[str, Any]]:
        with self.lock:
            return [item for item in self.events if item["event"] == event]

    def wait_for(self, predicate: Any, *, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.005)
        return bool(predicate())


def _inbox(tmp_path: Path) -> InboxService:
    transport = _LoopbackTransport()
    service = InboxService(tmp_path / "inbox.sqlite3", transport)
    transport.bind(service)
    return service


class _TurnApp:
    """One application with a fake-clock hook service and a recording lane."""

    def __init__(
        self,
        tmp_path: Path,
        clock: dict[str, int],
        *,
        actor_host=None,
        inbox_path: Path | None = None,
        reminder_factory: Any = None,
    ) -> None:
        self.clock = clock
        self.inbox = _inbox(inbox_path or tmp_path / "inbox.sqlite3")
        self.recorder = _Recorder()
        dependencies = dict(_daemon_dependencies())
        if reminder_factory is None:
            reminder_factory = dependencies.pop("reply_reminder_consumer_factory", None)
        else:
            dependencies.pop("reply_reminder_consumer_factory", None)
        self.app = DaemonApplication(
            state_dir=tmp_path / "state",
            socket_path=tmp_path / "daemon.sock",
            node_id=NODE,
            owner=OWNER,
            reply_reminder_consumer_factory=reminder_factory,
            **dependencies,
        )
        self.app._inbox = self.inbox
        self.app._presence = object()
        self.app._harnesses = object()
        self.app._cell_delivery = AdmittingCellDelivery()
        self.app._adapters = None
        if self.app.agents.get(A_NAME) is None:
            self.app.handle("agent.create", {"name": A_NAME})

        if actor_host is None:
            actor_host = self.app._agent_session_domains.actor_hosts.host_for("hooks")
        self.bus = HookBus(actor_host=actor_host)
        self.hooks = DaemonHookService(
            bus=self.bus,
            config_path_for_agent=lambda _actor: tmp_path / "absent" / "hooks.json",
            consumers={},
            handler_notifier=lambda *_args, **_kwargs: None,
            clock_ms=lambda: clock["now"],
        )
        self.app._daemon_hooks = self.hooks
        self.hooks.register_consumer(
            "recorder",
            self.recorder,
            ("turn.started", "turn.completed", "turn.failed"),
        )
        if reminder_factory is not None:
            wire_reply_reminder_hooks(
                inbox=self.inbox,
                node_id=NODE,
                clock_ms=lambda: clock["now"],
                consumer_factory=reminder_factory,
                daemon_hooks=self.hooks,
            )

    @property
    def a_uri(self) -> str:
        """Carrier A's official address: its agent record's URI.

        Once id-form minting is on this is the ``a.`` id URI, not the name
        URI ``A_URI`` spells (the ruling-X read-only alias).
        """

        agent = self.app.agents.get(A_NAME)
        assert agent is not None
        return agent.uri

    def close(self) -> None:
        assert self.bus.close(5.0)
        self.app._close()
        self.inbox.close()


def _wall_clock() -> dict[str, int]:
    """A fake clock anchored at wall time.

    The pending.list fetched stamp uses the process clock, so the reminder
    window tests anchor the fake clock at wall time: a fetch taken between
    the calls always lands inside [startedAtMs, endedAtMs].
    """

    return {"now": time.time_ns() // 1_000_000}
