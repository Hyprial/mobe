"""Shared real-actor fixtures for I5-3 inbox origin custody tests.

Decision (S9-A, the legacy ``session.*`` IPC methods are deleted):
``register_session`` and ``unregister_session`` are gone with
``session.register`` and ``session.unregister``.  Decision (S9 layer F,
2026-12-09): the stored interactive session rows are deleted too, so no
helper seeds one.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mobe.core.app.application import DaemonApplication
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    DeliveryLifecycle,
    InboxMessage,
    MemoryDeliveryTransport,
)
from mobe.core.app.runtime import DaemonEventBridge
from tests.support.members import bring_member_online
from mobe.core.app.daemon_wiring import daemon_dependencies as _app_injections
from tests.support.runtime.cell_delivery import AdmittingCellDelivery

SENDER = "agent:op:node-1:driver"


class SilentEvents:
    def publish(self, _event: object) -> None:
        return None


class RecordingLogger:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: list[tuple[str, str, str, dict[str, Any]]] = []

    def __call__(
        self, level: str, component: str, event: str, **fields: Any
    ) -> None:
        with self._lock:
            self.events.append((level, component, event, dict(fields)))

    def snapshot(self) -> tuple[tuple[str, str, str, dict[str, Any]], ...]:
        with self._lock:
            return tuple(self.events)


class RecordingHarnesses:
    def __init__(self, actors: tuple[str, ...] = ("worker",), *, answer: bool = True) -> None:
        self._actors = actors
        self.answer = answer
        self.envelopes: list[object] = []
        self.steers: list[object] = []
        self.generations: dict[str, int] = {actor: 1 for actor in actors}
        self.worker_refs: dict[tuple[str, str], str] = {}

    def streaming_actors(self) -> tuple[str, ...]:
        return self._actors

    def streaming_generations(self) -> dict[str, int]:
        return dict(self.generations)

    def projected_worker_session_refs(self) -> dict[tuple[str, str], str]:
        return dict(self.worker_refs)

    def dispatch(self, envelope: object) -> bool:
        self.envelopes.append(envelope)
        return self.answer

    def steer(self, envelope: object) -> bool:
        self.steers.append(envelope)
        return True

    def stop(self) -> None:
        return None

    def status(self) -> tuple[()]:
        return ()

    def reconcile(self) -> int:
        return 0

    def reconcile_session_refs(self) -> None:
        return None

    def drain_results(self) -> tuple[()]:
        return ()

    def drain_progress(self) -> tuple[()]:
        return ()


class StubPresence:
    def actor_online(self, _actor: str) -> bool:
        return True

    def online_actors(self) -> tuple[str, ...]:
        return ()

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()


def make_message(
    message_id: str,
    recipient: str,
    *,
    sender: str = SENDER,
    intent: str = "request",
    body: str | None = None,
    summary: str | None = None,
    created_at_ms: int = 1,
    expires_at_ms: int | None = None,
    idempotency_key: str | None = None,
) -> InboxMessage:
    text = body if body is not None else f"body-{message_id}"
    return InboxMessage(
        message_id=message_id,
        conversation_id=f"c-{message_id}",
        sender=sender,
        recipient=recipient,
        payload=json.dumps({"message": text}).encode(),
        intent=intent,
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=created_at_ms,
        expires_at_ms=expires_at_ms,
        idempotency_key=idempotency_key,
        summary=summary if summary is not None else f"summary-{message_id}",
    )


def make_notice(
    message_id: str,
    recipient: str,
    *,
    created_at_ms: int = 1,
) -> InboxMessage:
    return InboxMessage(
        message_id=message_id,
        conversation_id=f"c-{message_id}",
        sender="system:mobe:node-1",
        recipient=recipient,
        payload=json.dumps({"message": f"notice-{message_id}", "systemNotice": True}).encode(),
        intent="system",
        lifecycle=DeliveryLifecycle.ONLINE_ONLY,
        created_at_ms=created_at_ms,
        summary=f"notice-{message_id}",
    )


def build_actor_app(tmp_path: Path, *, actors: tuple[str, ...] = ("alpha", "beta")) -> tuple[DaemonApplication, DeliveryCustodyCoordinator, DeliveryCustodyFacade]:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    app = DaemonApplication(
        state_dir=state_dir,
        socket_path=state_dir / "daemon.sock",
        node_id="node-1",
        owner="op",
        **_app_injections(),
    )
    try:
        db = state_dir / "inbox.sqlite3"
        coordinator = DeliveryCustodyCoordinator(
            db,
            MemoryDeliveryTransport(),
            SilentEvents(),
            node_id="node-1",
            actor_host=app._agent_session_domains.actor_hosts.host_for("inbox-authority"),
            session_current=app._origin_session_current,
        )
        facade = DeliveryCustodyFacade(coordinator, db)
        app._inbox_coordinator = coordinator
        app._inbox = facade  # type: ignore[assignment]
        app._harnesses = RecordingHarnesses(())  # type: ignore[assignment]
        app._presence = StubPresence()  # type: ignore[assignment]
        app._cell_delivery = AdmittingCellDelivery()
        for name in actors:
            if app.agents.get(name) is None:
                app.handle("agent.create", {"name": name})
        return app, coordinator, facade
    except BaseException:
        app._close()
        app._close_home_lease()
        raise


def close_app(app: DaemonApplication, facade: DeliveryCustodyFacade) -> None:
    try:
        if getattr(app, "_inbox", None) is not facade:
            facade.close()
    finally:
        app._close()
        app._close_home_lease()


def register_managed_worker(
    app: DaemonApplication,
    name: str,
    worker_ref: str,
    *,
    harnesses: RecordingHarnesses,
    harness_kind: str = "codex",
) -> str:
    app._harnesses = harnesses  # type: ignore[assignment]
    bring_member_online(
        app, name, worker_ref, harness=harness_kind, headless=True, cwd=f"/work/{name}"
    )
    return app.agents.require(name).uri


def build_bridge(
    tmp_path: Path,
    facade: DeliveryCustodyFacade,
    harnesses: RecordingHarnesses,
    *,
    actor_host: Any,
    harness_actor_uri: Any = None,
    desired_state: DesiredStateStore | None = None,
    actor_mode: bool = True,
    logger: Callable[..., None] | None = None,
) -> DaemonEventBridge:
    state_dir = tmp_path / "bridge-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return DaemonEventBridge(
        state_dir=state_dir,
        node_id="node-1",
        desired_state=desired_state or DesiredStateStore(state_dir / "desired-state.json"),
        transport=MemoryDeliveryTransport(),  # type: ignore[arg-type]
        inbox=facade,  # type: ignore[arg-type]
        harnesses=harnesses,  # type: ignore[arg-type]
        harness_actor_uri=harness_actor_uri or (lambda name: name),
        cell_delivery=AdmittingCellDelivery(),  # type: ignore[arg-type]
        actor_mode=actor_mode,
        actor_host=actor_host,
        logger=logger,
    )


def _safe_read(fn: Callable[[], Any]) -> Any:
    """Run one stand-in read for the failure report, keeping only an error's type.

    An exception raised through a payload carries that payload in its text, and
    this report reaches the public CI log, so ``str(error)`` is never shown.
    """

    try:
        return fn()
    except Exception as error:  # noqa: BLE001
        return f"<error:{type(error).__name__}>"


_DIAGNOSTIC_FIELDS = {
    "dispatch.offer_failed": ("deliveryId", "worker"),
    "harness.batch.spill_fallback": ("agent", "errorType"),
}
_IDENTIFIER_END = "([{'\" \t\r\n:;,)"


def _identifier(value: Any) -> Any:
    """Cut a string down to its leading identifier; other values pass through.

    ``errorType``, ``code`` and ``phase`` are identifiers by contract, but the
    report must not trust a logger for that: anything after the identifier is
    dropped, so a value such as ``SomeError('body text')`` prints as
    ``SomeError``.
    """

    if not isinstance(value, str):
        return value
    for index, char in enumerate(value):
        if char in _IDENTIFIER_END:
            return value[:index]
    return value


def _describe_fields(fields: dict[str, Any]) -> str:
    """List the names of a recorded event's fields, never their values."""

    return ", ".join(sorted(fields, key=str))


def _summarize_dispatch_reasons(
    events: tuple[tuple[str, str, str, dict[str, Any]], ...],
) -> str:
    """Name the dispatch events that explain a shortfall.

    Only the fields named in ``_DIAGNOSTIC_FIELDS`` are printed with their
    values: an offer failure's ``detail`` holds the worker's raw error text,
    which can quote a message body.  Identifier fields are cut to the
    identifier, so a value that is not one cannot carry text after it.
    """

    reasons: list[str] = []
    for _level, _component, event, fields in events:
        if event == "harness.dispatch.agent_timeout":
            reasons.append(
                f"harness.dispatch.agent_timeout(agent={fields.get('agent')!r}, "
                f"durationMs={fields.get('durationMs')!r}, "
                f"code={_identifier(fields.get('code'))!r})"
            )
        elif event == "harness.actor.failed":
            reasons.append(
                f"harness.actor.failed(actor={fields.get('actor')!r}, "
                f"phase={_identifier(fields.get('phase'))!r}, "
                f"errorType={_identifier(fields.get('errorType'))!r})"
            )
        elif event in _DIAGNOSTIC_FIELDS:
            reasons.append(
                f"{event}("
                + ", ".join(
                    f"{name}={_identifier(fields.get(name))!r}"
                    for name in _DIAGNOSTIC_FIELDS[event]
                )
                + ")"
            )
    return "; ".join(reasons) if reasons else "none"


def format_dispatch_diagnostics(
    bridge: DaemonEventBridge,
    *,
    expected: int,
    got: int,
    elapsed_ms: int,
    events: tuple[tuple[str, str, str, dict[str, Any]], ...],
) -> str:
    """Describe one dispatch shortfall for the failure message.

    The text reaches the public CI log.  It names message ids, error types and,
    for every recorded event, the event's name and the names of its fields.  No
    exception text and no free-text field value is printed, because either can
    quote a message body.
    """

    actors = _safe_read(lambda: tuple(bridge.harnesses.streaming_actors()))
    actor_list = actors if isinstance(actors, tuple) else ()
    blocked = (
        _safe_read(
            lambda: {
                actor: bool(bridge._blocked_actor(bridge.harness_actor_uri(actor)))  # noqa: SLF001
                for actor in actor_list
            }
        )
        if bridge._blocked_actor is not None  # noqa: SLF001
        else None
    )
    origin_claims = _safe_read(
        lambda: {
            mid: f"{claim.owner_kind.value}:{claim.owner_actor}:{claim.owner_id}@{claim.claim_seq}"
            for mid, claim in bridge.inbox.read_origin_claims().items()
        }
    )
    inbox_by_actor: dict[str, dict[str, Any]] = {}
    for actor in actor_list:
        recipient = bridge.harness_actor_uri(actor)
        pending = _safe_read(
            lambda r=recipient: [m.message_id for m in bridge.inbox.pending_messages(r)]
        )
        dispatchable = _safe_read(
            lambda r=recipient: [
                m.message_id for m in bridge.inbox.dispatchable_messages(r)
            ]
        )
        inspect_ids: list[str] = []
        if isinstance(pending, list):
            inspect_ids.extend(pending)
        if isinstance(origin_claims, dict):
            for mid in origin_claims:
                if mid not in inspect_ids:
                    inspect_ids.append(mid)
        fetched = _safe_read(
            lambda ids=tuple(inspect_ids): {
                mid: bridge.inbox.has_fetched(mid) for mid in ids
            }
        )
        inbox_by_actor[actor] = {
            "recipient": recipient,
            "pending": pending,
            "dispatchable": dispatchable,
            "fetched": fetched,
        }
    offers = bridge._dispatch_offers  # noqa: SLF001
    if offers is None:
        offer_state: Any = None
    else:
        active_offers = {
            actor: (active.operation_id, offers.active_elapsed_ms(actor))
            for actor in actor_list
            if (active := offers.active(actor)) is not None
        }
        offer_state = {
            "active": active_offers,
            "projection": _safe_read(offers.projection),
        }
    envelopes = getattr(bridge.harnesses, "envelopes", None)
    harness_state = {
        "envelopes": len(envelopes) if isinstance(envelopes, list) else envelopes,
        "answer": getattr(bridge.harnesses, "answer", None),
    }
    bridge_state = {
        "inflight": tuple(bridge._inflight.keys()),  # noqa: SLF001
        "batch_claims": dict(bridge._batch_claims),  # noqa: SLF001
        "pending_batch_claims": tuple(bridge._pending_batch_claims.keys()),  # noqa: SLF001
        "pending_batch_fetches": dict(bridge._pending_batch_fetches),  # noqa: SLF001
        "pending_settle_results": tuple(bridge._pending_settle_results.keys()),  # noqa: SLF001
        "cell_offered": list(getattr(bridge._cell_delivery, "offered", ())),  # noqa: SLF001
    }
    reason = _summarize_dispatch_reasons(events)
    described_events = [
        f"({level!r}, {component!r}, {event!r}, fields=[{_describe_fields(fields)}])"
        for level, component, event, fields in events
    ]
    return (
        f"_dispatch_harness_deliveries() == {expected} failed: got={got} "
        f"elapsed_ms={elapsed_ms} reason={reason}\n"
        f"  events={described_events}\n"
        f"  mode=actor_mode:{bridge._actor_mode} timeout_ms:{bridge._dispatch_agent_timeout_ms} "  # noqa: SLF001
        f"streaming_actors:{actors} blocked:{blocked}\n"
        f"  inbox={inbox_by_actor} origin_claims={origin_claims}\n"
        f"  bridge={bridge_state}\n"
        f"  harnesses={harness_state}\n"
        f"  offers={offer_state}"
    )


def assert_dispatch_deliveries(
    bridge: DaemonEventBridge,
    expected: int,
    *,
    logger: RecordingLogger | None = None,
) -> int:
    active_logger = logger
    if active_logger is None and isinstance(bridge._logger, RecordingLogger):  # noqa: SLF001
        active_logger = bridge._logger  # noqa: SLF001
    before = len(active_logger.snapshot()) if active_logger is not None else 0
    started = time.monotonic()
    got = bridge._dispatch_harness_deliveries()  # noqa: SLF001
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if got != expected:
        events = (
            active_logger.snapshot()[before:]
            if active_logger is not None
            else ()
        )
        raise AssertionError(
            format_dispatch_diagnostics(
                bridge,
                expected=expected,
                got=got,
                elapsed_ms=elapsed_ms,
                events=events,
            )
        )
    return got
