"""#1803 end to end: a real DaemonApplication, real PAC store, real inbox row.

Unit tests pin planning and idempotency against a recording sender.  This one
runs the same reminder through the production shape instead: the daemon's own
``DaemonPacNotificationSender`` over an ``InboxDeliveryIoAdapter`` whose
transport really commits an inbox row, so "the reminder was delivered" is a
committed durable fact rather than a spy's argument list.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    MemoryDeliveryTransport,
)
from mobe.core.domain.messaging.inbox.links.io import (
    CorrelatedInboxEventRouter,
    InboxDeliveryIoAdapter,
    InboxIoError,
)
from mobe.core.domain.messaging.inbox.links.local_link import LocalFirstDeliveryTransport
from mobe.core.domain.pac.actors.daemon import DaemonPacNotificationSender
from mobe.core.domain.pac.held_reminder import HeldReminder, HeldReminderConfig
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService
from mobe.core.app.daemon_wiring import daemon_dependencies

from .support import HOUR_MS, Clock, fail_node, reminder_rows
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.support.golden.app import ALPHA, OWNER_USER, golden_daemon as golden_daemon
from tests.support.actor_hosts import new_actor_host
from tests.support.pac import load_authored_workflow

CREATOR = "agent:test:machine:pm"
OPERATOR = "user:test"


def test_pac_notification_from_human_preserves_the_recorded_addresses(golden_daemon, monkeypatch):
    daemon = golden_daemon()
    app = daemon.app
    pin_owner(app, monkeypatch)
    pac = DaemonPacNotificationSender(app)
    request = dict(text="held reminder", conversation_id="pac-workflow", summary="held reminder")
    for index, original_sender in enumerate((OWNER_USER, BOUND_TARGET)):
        receipt = pac.send(recipient=BOUND_TARGET, sender=original_sender, idempotency_key=f"notice-{index}", **request)
        rows = [row for row in app._inbox.pending_messages(BOUND_TARGET) if row.message_id == receipt]
        assert [(row.sender, row.recipient) for row in rows] == [(original_sender, BOUND_TARGET)]

    with pytest.raises(InboxIoError) as retired:
        pac.send(recipient=OWNER_USER, sender=OWNER_USER, idempotency_key="retired", **request)
    assert retired.value.code == "TARGET_UNRESOLVED"


def test_report_from_live_agent_uses_the_stored_uid_without_reselecting_the_owner(golden_daemon, monkeypatch):
    daemon = golden_daemon()
    app = daemon.app
    pin_owner(app, monkeypatch)
    request = dict(recipient=BOUND_TARGET, sender=ALPHA, idempotency_key="persisted-agent-report",
                   text="agent report", conversation_id="pac-workflow", summary="agent report")
    pac = DaemonPacNotificationSender(app)
    reference = pac.send(**request)
    assert pac.send(**request) == reference
    message, = app._inbox.pending_messages(BOUND_TARGET)
    assert (message.sender, message.recipient, message.message_id) == (ALPHA, BOUND_TARGET, reference)
    assert app.agents.destroy("alpha")
    assert pac.send(**request) == reference
    assert [row.message_id for row in app._inbox.pending_messages(BOUND_TARGET)] == [reference]
    assert not app._inbox.pending_messages(OWNER_USER) and not daemon.user_delivery.requests


def test_persisted_graph_reminder_retries_only_its_recorded_uid_destination(golden_daemon, monkeypatch):
    daemon = golden_daemon()
    workflow = daemon.enable_workflows()
    app = daemon.app
    reviewer = app.agents.require("beta").uri
    run = workflow.start(
        sender=BOUND_TARGET, operation_key="persisted-user-creator",
        yaml_text=f"version: 2\nname: held\non_failure: hold\nnodes:\n  - id: review\n    role: review\n    owner: {reviewer}\n    task: review",
    )["runId"]
    daemon.workflow_tick()
    fail_node(workflow, run, "review")
    app._compose_held_reminder()
    reminder = app._held_reminder
    reminder._clock = daemon.clock.ms
    reminder._wake_delivery = None
    daemon.clock.advance(7 * HOUR_MS)
    try:
        notice, = reminder.run_once()
    finally:
        reminder.close()
    daemon.workflow_tick()
    waiting, = reminder_rows(workflow, run)
    assert waiting["message_id"] is None and waiting["failed_at"] is None
    assert not app._inbox.pending_messages(BOUND_TARGET)
    assert not app._inbox.pending_messages(OWNER_USER) and not daemon.user_delivery.requests
    pin_owner(app, monkeypatch, "renamed")
    daemon.workflow_tick()
    row, = reminder_rows(workflow, run)
    deliveries = app._inbox.pending_messages(BOUND_TARGET)
    message, = [item for item in deliveries if item.message_id == row["message_id"]]
    assert (message.sender, message.recipient) == (BOUND_TARGET, BOUND_TARGET)
    assert (row["event_id"], row["message_id"]) == (notice, message.message_id)
    assert b"PAC held-reminder:" in message.payload and run in message.conversation_id
    daemon.workflow_tick()
    assert app._inbox.pending_messages(BOUND_TARGET) == deliveries
    assert not app._inbox.pending_messages(OWNER_USER) and not daemon.user_delivery.requests


@pytest.mark.parametrize(("reused_name", "previously_bound"), [(False, False), (True, False), (True, True)])
def test_missing_graph_creator_reminds_the_bound_uid_when_it_becomes_available(
    golden_daemon, monkeypatch, reused_name, previously_bound,
):
    daemon = golden_daemon(id_form=True)
    app = daemon.app
    workflow = daemon.enable_workflows()
    creator = "agent:op:node-1:former-creator"
    if reused_name:
        assert app.agents.create("former-creator").uri != creator
    if previously_bound:
        pin_owner(app, monkeypatch)
    monkeypatch.setattr(app, "user_id", None)
    reviewer = app.agents.require("beta").uri
    graph = workflow.start(
        yaml_text=f"""version: 2
name: reminder
on_failure: hold
nodes:
  - id: review
    role: review
    owner: {reviewer}
    task: review""",
        sender=creator, operation_key="removed-creator",
    )["graphId"]
    daemon.workflow_tick()
    fail_node(workflow, graph, "review")
    app._compose_held_reminder()
    hour = app._held_reminder
    hour._clock = daemon.clock.ms
    hour._wake_delivery = None
    daemon.clock.advance(7 * HOUR_MS)
    try:
        assert hour.run_once() == []
        assert reminder_rows(workflow, graph) == []
        pin_owner(app, monkeypatch)
        notice, = hour.run_once()
        monkeypatch.setattr(app, "user_id", None)
        daemon.workflow_tick()
        waiting, = reminder_rows(workflow, graph)
        assert waiting["message_id"] is None and waiting["failed_at"] is None
        assert not app._inbox.pending_messages(BOUND_TARGET)
        pin_owner(app, monkeypatch, "renamed")
        daemon.workflow_tick()
        row, = reminder_rows(workflow, graph)
        assert row["event_id"] == notice
        assert row["recipient"] == BOUND_TARGET
        assert row["sender"] == creator
        delivery, = app._inbox.pending_messages(BOUND_TARGET)
        assert delivery.message_id == row["message_id"]
        assert delivery.sender == creator
        assert graph in delivery.conversation_id
        assert b"PAC held-reminder:" in delivery.payload
        assert hour.run_once() == []
    finally:
        hour.close()


def _app(tmp_path: Path) -> DaemonApplication:
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    app = DaemonApplication(
        state_dir=state,
        socket_path=tmp_path / "daemon.sock",
        node_id="machine",
        owner="test",
        zenoh_listen=("tcp/127.0.0.1:0",),
        zenoh_connect=(),
        **daemon_dependencies(),
    )
    app.network_isolated = True
    return app


def _inbox_adapter(tmp_path: Path):
    router = CorrelatedInboxEventRouter()
    transport = LocalFirstDeliveryTransport(
        MemoryDeliveryTransport(),
        origin_node="machine",
        local_owner="test",
        local_node_id="machine",
    )
    coordinator = DeliveryCustodyCoordinator(
        tmp_path / "inbox.sqlite3",
        transport,
        router,
        mailbox_capacity=8,
        io_capacity=2, actor_host=new_actor_host(),
    )
    facade = DeliveryCustodyFacade(coordinator, tmp_path / "inbox.sqlite3")
    transport.bind_receiver(facade.receive)
    adapter = InboxDeliveryIoAdapter(
        coordinator,
        router,
        resolve_target=lambda target: target,
        clock_ms=lambda: 1_000,
        completion_timeout=2.0,
        deliver_user=lambda *_args: True,
    )
    return coordinator, facade, adapter


def test_held_graph_delivers_one_durable_reminder_to_a_real_daemon_inbox(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    coordinator, facade, adapter = _inbox_adapter(tmp_path)
    app._pac_notification_io = adapter
    app.agents.create("pm")
    clock = Clock()
    workflow = GraphWorkflowService(
        state_dir=app.state_dir,
        owner="test",
        machine="machine",
        sender=DaemonPacNotificationSender(app),
        clock_ms=clock,
        start_thread=False,
        load_authored=load_authored_workflow,
    )
    hour = HeldReminder(
        database=workflow.database,
        owner="test",
        config=HeldReminderConfig(threshold_ms=6 * HOUR_MS),
        creator_exists=app.agents.exists,
        operator_route=OPERATOR,
        clock_ms=clock,
        wake_delivery=lambda: workflow._tick(),
    )
    try:
        graph = workflow.start(
            yaml_text="\n".join(
                [
                    "version: 2",
                    "name: held-e2e",
                    "on_failure: hold",
                    "nodes:",
                    "  - id: review",
                    f"    owner: {CREATOR}",
                    "    task: review it",
                ]
            ),
            sender=CREATOR,
            operation_key="held-e2e",
        )["graphId"]
        workflow._tick()
        row = next(
            node for node in workflow.status(run_id=graph)["nodes"]
            if node["nodeId"] == "review"
        )
        workflow.fail(
            graph_id=graph,
            node_id="review",
            actor=CREATOR,
            request_id=row["requestId"],
            reason_ref="output:review",
        )
        held = workflow.status(run_id=graph)
        assert held["state"] == "held"
        clock.advance(7 * HOUR_MS)

        assert len(hour.run_once()) == 1
        workflow._tick()

        # The inbox already holds the earlier turn and failure alert; the
        # reminder is the row this feature owns.
        rows = [
            item for item in facade.pending_all()
            if item.recipient == CREATOR and b"PAC held-reminder:" in item.payload
        ]
        assert len(rows) == 1
        body = rows[0].payload.decode()
        assert graph in body
        assert "output:review" in body
        assert rows[0].sender == CREATOR

        # Re-running inside the window is a durable no-op, not a second send.
        clock.advance(24 * HOUR_MS - 1)
        assert hour.run_once() == []
        workflow._tick()
        assert len(
            [
                item for item in facade.pending_all()
                if item.recipient == CREATOR
                and b"PAC held-reminder:" in item.payload
            ]
        ) == 1
        clock.advance(1)
        assert len(hour.run_once()) == 1
        workflow._tick()
        rows = [
            item for item in facade.pending_all()
            if item.recipient == CREATOR and b"PAC held-reminder:" in item.payload
        ]
        assert len(rows) == 2
        assert len({item.message_id for item in rows}) == 2
        after = workflow.status(run_id=graph)
        assert after["state"] == held["state"]
        assert after["nodes"] == held["nodes"]
    finally:
        hour.close()
        workflow.close()
        coordinator.drain(timeout=2.0)
        app._close()
        app._close_home_lease()


@pytest.mark.parametrize("enabled", ["0", "1"])
def test_application_composition_owns_the_reminder_and_runs_it_after_restore(
    tmp_path: Path, monkeypatch, enabled: str,
) -> None:
    """The daemon wires the reminder; restore's own call runs it immediately."""

    monkeypatch.setenv("MOBE_PAC_HELD_REMINDER", enabled)
    monkeypatch.setenv("MOBE_PAC_HELD_REMINDER_THRESHOLD_SECONDS", "3600")
    app = _app(tmp_path)
    coordinator, _facade, adapter = _inbox_adapter(tmp_path)
    app._pac_notification_io = adapter
    creator = app.agents.create("pm").uri
    clock = Clock()
    workflow = GraphWorkflowService(
        state_dir=app.state_dir,
        owner="test",
        machine="machine",
        sender=DaemonPacNotificationSender(app),
        clock_ms=clock,
        start_thread=False,
        load_authored=load_authored_workflow,
    )
    try:
        graph = workflow.start(
            yaml_text="\n".join(
                [
                    "version: 2",
                    "name: composed",
                    "on_failure: hold",
                    "nodes:",
                    "  - id: review",
                    f"    owner: {creator}",
                    "    task: review it",
                ]
            ),
            sender=creator,
            operation_key="composed",
        )["graphId"]
        workflow._tick()
        row = next(
            node for node in workflow.status(run_id=graph)["nodes"]
            if node["nodeId"] == "review"
        )
        workflow.fail(
            graph_id=graph,
            node_id="review",
            actor=creator,
            request_id=row["requestId"],
            reason_ref="output:review",
        )
        clock.advance(2 * HOUR_MS)
        app._workflow_service = workflow

        app._compose_held_reminder()
        assert app._held_reminder is not None
        assert app._held_reminder.config.threshold_ms == HOUR_MS
        # Keep the composed reminder on the graph's test clock: at two hours
        # the environment threshold fires, but the default six hours would not.
        app._held_reminder._clock = clock
        app._start_held_reminder()
        workflow._tick()

        assert any(
            item.recipient == creator and b"PAC held-reminder:" in item.payload
            for item in _facade.pending_all()
        ) is (enabled == "1")
        app._held_reminder.close()
        app._held_reminder = None
    finally:
        workflow.close()
        coordinator.drain(timeout=2.0)
        app._close()
        app._close_home_lease()
