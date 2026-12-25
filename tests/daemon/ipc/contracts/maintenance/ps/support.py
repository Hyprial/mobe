"""Isolated fixtures and producer doubles for daemon ``ps`` contract tests."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.messaging.status.refresh import (
    CoalescedRefreshAuthority,
)
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.domain.messaging.inbox import (
    AckResult,
    DeliveryLifecycle,
    InboxMessage,
    SubmissionResult,
)
from mobe.core.domain.cells.kinds.agent.state.worker_state import desired_generation
from mobe.kernel import HarnessLaunchSpec
from tests.shell.diagnostics.test_ps_status_snapshot import (
    CountingSupervisor,
    FakeInbox,
    NODE,
    OWNER,
    StubPresence,
    _InlineLifecycleManager,
)
from tests.support.application_port import FakeMaintenancePort

class _StatusTransport:
    def transport_info(self) -> dict[str, object]:
        return {}

    def close(self) -> None:
        return None


TOP_LEVEL_CORE_FIELDS = frozenset(
    {
        "daemon",
        "zenoh",
        "duplicateInstance",
        "maintenance",
        "storageHealth",
        "orphanPersistence",
        "forwarding",
        "tailnet",
        "workflowWorkerCleanup",
        "connectors",
        "restore",
        "executionRuntimes",
        "orphanProcesses",
        "adapters",
        "agents",
        "interactiveSessions",
        "pendingMessages",
        "historicalInboxRecipients",
        "outboxCount",
        "custodyCount",
        "meshNodes",
        "mailboxes",
    }
)

DAEMON_CORE_FIELDS = frozenset(
    {
        "running",
        "pid",
        "epoch",
        "version",
        "nodeId",
        "owner",
        "socket",
        "lifecycle",
        "systemNotices",
        "hooks",
        "dispatchWithoutPacCount",
        "dispatchConversationCount",
        "fetchReceiptHints",
        "dispatchCadence",
        "dispatchState",
        "dispatchOffers",
        "holdRefresh",
        "progressPublish",
        "orphanCollection",
        "ipcRequests",
        "ipcClients",
        "routineCoordinator",
        "logWriter",
        "ipcStats",
        "degradedRedemption",
        "statePersistenceLatency",
    }
)

IPC_STATS_FIELDS = frozenset(
    {
        "sinceMs",
        "processCpuSeconds",
        "coverageCpuMs",
        "methods",
        "sessionActor",
        "agentActor",
        "effectAdmission",
        "sessionPersistenceIo",
        "statePersistence",
        "runtime",
        "runtimeOverflowFolds",
        "instrumentedCpuMs",
        "ipcPathCpuMs",
    }
)


class RichInbox(FakeInbox):
    """Inbox double exposing pending rows, historical counts, notices, and holds."""

    def __init__(
        self,
        pending: tuple[InboxMessage, ...] = (),
        *,
        historical_counts: tuple[tuple[str, int], ...] = (),
        outbox: int = 0,
        custody: int = 0,
        notices: dict[str, int] | None = None,
    ) -> None:
        super().__init__(pending)
        self._historical_counts = historical_counts
        self._outbox = outbox
        self._custody = custody
        self._notices = dict(notices) if notices is not None else {"total": 0}

    def pending_recipient_counts(self) -> tuple[tuple[str, int], ...]:
        counts: dict[str, int] = {}
        for message in self.pending:
            counts[message.recipient] = counts.get(message.recipient, 0) + 1
        for recipient, count in self._historical_counts:
            counts[recipient] = counts.get(recipient, 0) + count
        return tuple(sorted(counts.items()))

    def outbox_count(self) -> int:
        return self._outbox

    def custody_count(self) -> int:
        return self._custody

    def system_notice_counts(self, node_id: str) -> dict[str, object]:
        return {"nodeId": node_id, **self._notices}

    def submit(self, message: InboxMessage) -> SubmissionResult:
        return SubmissionResult(message.message_id, accepted=True)

    def ack(self, actor: str, message_id: str) -> AckResult:
        return AckResult(message_id, acknowledged=False)


class RichSupervisor(CountingSupervisor):
    """Supervisor double emitting custom connector rows, orphans, and persistence stats."""

    def __init__(
        self,
        rows: tuple[dict[str, object], ...] = (),
        *,
        orphans: tuple[dict[str, object], ...] = (),
        persistence: dict[str, object] | None = None,
    ) -> None:
        super().__init__()
        self._rows = rows
        self._orphans = orphans
        self._persistence = persistence if persistence is not None else {"persisted": 0}

    def status(self) -> tuple[dict[str, object], ...]:
        self.status_calls += 1
        return tuple(dict(row) for row in self._rows)

    def orphan_status(self) -> tuple[dict[str, object], ...]:
        return tuple(dict(item) for item in self._orphans)

    def orphan_persistence_stats(self) -> dict[str, object]:
        return dict(self._persistence)


class RichPresence(StubPresence):
    """Presence double reporting mesh hosts and mailboxes."""

    def __init__(
        self,
        *,
        actors: tuple[str, ...] = (),
        mailboxes: tuple[str, ...] = (),
    ) -> None:
        super().__init__(actors)
        self._mailboxes = mailboxes

    def raw_online_actors(self) -> tuple[str, ...]:
        return self._online

    def liveness_keeps(self, actor: str) -> bool:
        return actor in self._online

    def online_mailboxes(self) -> tuple[str, ...]:
        return self._mailboxes


@dataclass(frozen=True)
class StubAdapterRow:
    payload: dict[str, object]

    def to_payload(self) -> dict[str, object]:
        return dict(self.payload)


class StubLarkClient:
    def __init__(self, rows: tuple[dict[str, object], ...]) -> None:
        self._rows = tuple(StubAdapterRow(row) for row in rows)

    def read_adapters(self) -> tuple[StubAdapterRow, ...]:
        return self._rows


class StubPacGc:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload

    def status(self) -> dict[str, object]:
        return dict(self._payload)

    def close(self, _timeout: float = 5.0) -> bool:
        return True


class StaticTransport:
    def __init__(
        self,
        status: dict[str, object] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.status = status if status is not None else {"state": "open", "generation": 1}
        self.error = error

    def session_health(self) -> dict[str, object]:
        if self.error is not None:
            raise self.error
        return dict(self.status)

    def transport_info(self) -> dict[str, object]:
        return {}

    def close(self) -> None:
        return None


class BlockingTransport:
    def __init__(self, status: dict[str, object] | None = None) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.status = status if status is not None else {"state": "open", "generation": 7}

    def session_health(self) -> dict[str, object]:
        self.entered.set()
        assert self.release.wait(5.0)
        return dict(self.status)

    def transport_info(self) -> dict[str, object]:
        return {}

    def close(self) -> None:
        self.release.set()


class ProxyPsApp(FakeMaintenancePort):
    """Minimal application double recording ``ps`` delegation and params copy."""

    def __init__(
        self,
        result: Any = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._result = result if result is not None else minimal_ps_payload()
        self._error = error

    def ps(self, params: dict[str, Any]) -> Any:
        self.calls.append(params)
        if self._error is not None:
            raise self._error
        return self._result


def close_application(app: DaemonApplication) -> None:
    """Release status refresh threads, domain actors, and locks cleanly."""

    try:
        app._status_refresh.close()
    finally:
        try:
            app._close()
        finally:
            app._close_home_lease()


def base_application(
    tmp_path: Path,
    *,
    owner: str = OWNER,
    node_id: str = NODE,
) -> DaemonApplication:
    """Create an isolated DaemonApplication with deterministic in-memory ports."""

    app = DaemonApplication(
        state_dir=tmp_path / "state",
        mobe_home=tmp_path / "home",
        socket_path=tmp_path / "daemon.sock",
        node_id=node_id,
        owner=owner,
        **daemon_dependencies(),
    )
    app._inbox = FakeInbox()  # type: ignore[assignment]
    app._harnesses = CountingSupervisor()  # type: ignore[assignment]
    app._presence = StubPresence()  # type: ignore[assignment]
    app._transport = _StatusTransport()  # type: ignore[assignment]
    app._lifecycle_manager = _InlineLifecycleManager(app)  # type: ignore[assignment]
    return app


def rich_application(
    tmp_path: Path,
    *,
    include_pac_gc: bool = True,
    degraded_restore_reason: str | None = None,
) -> DaemonApplication:
    """Create an isolated application exercising agents, connectors, restore, and inbox state."""

    now_ms = 2_000_000_000_000
    app = base_application(tmp_path)
    try:
        app._restore_now_ms = lambda: now_ms  # type: ignore[method-assign]

        worker = app.agents.create("worker", preferred_harness="claude")
        helper = app.agents.create("helper")
        app.agents.create("mobe-user", capabilities={"template": "user"})
        app.agents.create("jev-bot", preferred_harness="jev")
        app.agents.create("dormant-bot", preferred_harness="claude")
        app.agents.create("blocked-bot", preferred_harness="agy")
        app.agents.create("unknown-bot", preferred_harness="claude")

        jev_spec = HarnessLaunchSpec(harness="jev", name="jev-bot", headless=True, cwd=str(tmp_path))
        dormant_spec = HarnessLaunchSpec(
            harness="claude", name="dormant-bot", headless=True, cwd=str(tmp_path)
        )
        blocked_spec = HarnessLaunchSpec(
            harness="agy", name="blocked-bot", headless=True, cwd=str(tmp_path)
        )
        for spec in (jev_spec, dormant_spec, blocked_spec):
            app.desired_state.upsert_harness(spec)

        app.agents.suppress_restore(
            "dormant-bot",
            desired_generation=desired_generation(dormant_spec),
            last_active_at_ms=now_ms - 17 * 3_600_000,
            idle_age_ms=17 * 3_600_000,
            restore_threshold_ms=12 * 3_600_000,
        )
        app.agents.block_agent("blocked-bot", reason="provider-quota")
        app._restore_activity_unknown.add("unknown-bot")
        app._restore_policy_degraded = degraded_restore_reason

        jev_uri = app._canonical_harness_uri("jev-bot", jev_spec)
        pending = (
            InboxMessage(
                message_id="msg-jev-1",
                conversation_id="conv-1",
                sender=worker.uri,
                recipient=jev_uri,
                payload=b"first",
                intent="chat",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                created_at_ms=now_ms - 1_000,
            ),
            InboxMessage(
                message_id="msg-jev-2",
                conversation_id="conv-1",
                sender=helper.uri,
                recipient="jev-bot",
                payload=b"second",
                intent="chat",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                created_at_ms=now_ms - 500,
            ),
        )
        app._inbox = RichInbox(
            pending,
            historical_counts=((f"agent:{OWNER}:old-node:worker", 2),),
            outbox=3,
            custody=1,
            notices={"total": 2, "unread": 1},
        )  # type: ignore[assignment]
        app._harnesses = RichSupervisor(
            rows=(
                {
                    "id": "jev:jev-bot",
                    "runtime": "jev",
                    "name": "jev-bot",
                    "running": True,
                    "inFlight": 1,
                },
                {
                    "id": "agy:blocked-bot",
                    "runtime": "agy",
                    "name": "blocked-bot",
                    "running": False,
                    "inFlight": 0,
                },
            ),
            orphans=({"pid": 99999, "runtime": "claude", "name": "stale-worker"},),
            persistence={"persisted": 1, "reclaimed": 0},
        )  # type: ignore[assignment]
        app._presence = RichPresence(
            actors=(NODE, "peer-node", worker.uri),
            mailboxes=("mailbox-node",),
        )  # type: ignore[assignment]
        app._lark_client = StubLarkClient(
            (
                {
                    "name": "lark-main",
                    "provider": "lark",
                    "desired": True,
                    "online": True,
                    "status": "online",
                    "streamHealth": "healthy",
                },
            )
        )  # type: ignore[assignment]
        if include_pac_gc:
            app._pac_gc = StubPacGc(
                {
                    "lastPassAtMs": now_ms - 5_000,
                    "lastRemovedCount": 1,
                    "removableBacklog": 0,
                }
            )  # type: ignore[assignment]
        else:
            app._pac_gc = None
        app.zenoh_listen = ["tcp/127.0.0.1:7447"]
        app.zenoh_connect = ["tcp/127.0.0.1:7448"]
        return app
    except BaseException:
        close_application(app)
        raise


def ipc_response(
    app: DaemonApplication,
    method: str,
    params: Any = None,
    *,
    request_id: str = "req-ps",
    extra_frame: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one newline-delimited JSON-RPC frame through ``app._response``."""

    frame: dict[str, Any] = {
        "version": 1,
        "id": request_id,
        "method": method,
        "params": {} if params is None else params,
    }
    if extra_frame:
        frame.update(extra_frame)
    return app._response(json.dumps(frame).encode("utf-8"))


def wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = 3.0,
    interval: float = 0.01,
) -> None:
    """Wait bounded time for an asynchronous status-refresh settlement."""

    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("condition did not settle within timeout")
        time.sleep(interval)


def install_refresh_authority(
    app: DaemonApplication,
    *,
    clock_ms: Callable[[], int] | None = None,
    capacity: int = 32,
    settlement_limit: int = 16,
    settlement_retention_ms: int = 120_000,
) -> CoalescedRefreshAuthority:
    """Replace the application's status refresh authority with a controlled instance."""

    app._status_refresh.close()
    authority = CoalescedRefreshAuthority(
        actor_host=app._actor_hosts.host_for("status-refresh"),
        capacity=capacity,
        workers=1,
        settlement_limit=settlement_limit,
        settlement_retention_ms=settlement_retention_ms,
        clock_ms=clock_ms,
    )
    app._status_refresh = authority
    return authority


def minimal_ps_payload() -> dict[str, Any]:
    """Representative minimal ``ps`` response matching the real producer shape."""

    return {
        "daemon": {
            "running": True,
            "pid": 4242,
            "epoch": "epoch-1",
            "version": "0.0.0-test",
            "nodeId": NODE,
            "owner": OWNER,
            "socket": "/tmp/daemon.sock",
            "lifecycle": {"running": True, "crashed": False, "lastError": None},
            "systemNotices": None,
            "hooks": [],
            "dispatchWithoutPacCount": 0,
            "dispatchConversationCount": 0,
            "fetchReceiptHints": None,
            "dispatchCadence": None,
            "dispatchState": None,
            "dispatchOffers": None,
            "holdRefresh": None,
            "progressPublish": None,
            "orphanCollection": None,
            "ipcRequests": None,
            "ipcClients": {
                "active": 0,
                "highWater": 0,
                "limit": 64,
                "saturated": False,
            },
            "routineCoordinator": None,
            "logWriter": None,
            "ipcStats": {
                "sinceMs": 1_000,
                "processCpuSeconds": 0.1,
                "coverageCpuMs": 0.0,
                "methods": {},
                "sessionActor": {},
                "agentActor": {},
                "effectAdmission": {},
                "sessionPersistenceIo": {},
                "statePersistence": {},
                "runtime": {},
                "runtimeOverflowFolds": 0,
                "instrumentedCpuMs": 0.0,
                "ipcPathCpuMs": 0.0,
            },
            "degradedRedemption": None,
            "statePersistenceLatency": {},
        },
        "zenoh": {
            "listen": ["tcp/127.0.0.1:7447"],
            "connect": [],
            "session": {
                "state": "unknown",
                "observedAtMs": None,
                "ageMs": None,
                "stale": True,
                "expired": True,
                "lastError": None,
                "refreshQueued": False,
                "refreshOperationId": None,
                "refreshState": "idle",
            },
            "isolated": False,
            "isolation": {"effective": False},
        },
        "duplicateInstance": {
            "active": False,
            "meshPeerGenerations": [],
            "startupRecord": None,
            "meshDetectionCoverage": "mesh token peers only",
        },
        "maintenance": {"stalled": False},
        "storageHealth": {
            "healthy": None,
            "checkedAtMs": None,
            "observedAtMs": None,
            "ageMs": None,
            "stale": True,
            "lastError": None,
        },
        "orphanPersistence": {},
        "forwarding": {"state": "off", "failures": 0, "pid": None},
        "tailnet": {
            "supported": False,
            "reason": "TAILNET_STATUS_PRODUCER_UNAVAILABLE",
            "self": {},
            "peers": [],
            "observedAtMs": None,
            "ageMs": None,
            "stale": True,
            "lastError": None,
        },
        "workflowWorkerCleanup": {"attention": []},
        "connectors": [],
        "restore": {
            "restoreThresholdMs": 43_200_000,
            "suppressedCount": 0,
            "oldestIdleAgeMs": None,
            "unknownActivityCount": 0,
            "blockedCount": 0,
            "oldestBlockedAgeMs": None,
            "degraded": False,
        },
        "executionRuntimes": [],
        "orphanProcesses": [],
        "adapters": [],
        "agents": [],
        "interactiveSessions": [],
        "pendingMessages": [],
        "historicalInboxRecipients": [],
        "outboxCount": 0,
        "custodyCount": 0,
        "meshNodes": [],
        "mailboxes": [],
    }
