"""A managed Pi may request one explicit connection for this turn only."""
from mobe.core.app.actor_custody import standalone_actor_host_registry

from dataclasses import replace
import sys

import pytest

from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
from mobe.core.edge.adapters.harness.pi.rpc_client import PiRpcClient
from mobe.core.edge.adapters.harness.pi.rpc_process import PiRpcProcess
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from ..support import FAKE_PI, delivery, spec, wait_for_results


def run_turn(tmp_path, mode, *, managed=True, **changes):
    launch = spec(session_ref="route-session")
    channel = build_worker_channel(
        actor="agent:op:node-1:pi-worker",
        session_ref="route-session",
        mobe_home=tmp_path / "home",
        state_dir=tmp_path / "state",
    ) if managed else None
    process = PiRpcProcess(
        launch,
        client_factory=lambda: PiRpcClient(
            launch, "route-session", command=(sys.executable, str(FAKE_PI)),
            env={"FAKE_PI_MODE": f"cell-{mode}"}, worker_channel=channel,
            startup_timeout_seconds=5,
        ),
        reconnect_delay_seconds=0.01,
    actor_host_fallback=standalone_actor_host_registry)
    try:
        assert process.wait_ready(timeout=5)
        assert process.enqueue(replace(delivery("delivery-1", "test"), **changes))
        result, = wait_for_results(process, 1)
        assert result.delivery_id == "delivery-1"
        return result
    finally:
        process.stop()


@pytest.mark.parametrize("label", ["done", "ask"])
def test_managed_explicit_turn_routes_exact_payload(tmp_path, label):
    result = run_turn(tmp_path, label)
    assert result.status is HarnessResultStatus.COMPLETED
    assert result.route_outcome == "next"
    assert result.route_label == label
    assert result.output == f"work for {label}"


@pytest.mark.parametrize("mode", [
    "text", "error", "stale", "push", "other", "twice", "failed",
    "retry", "auto-retry", "fallback",
])
def test_no_route_from_text_or_an_unusable_decision(tmp_path, mode):
    result = run_turn(tmp_path, mode)
    assert result.route_outcome == "done"
    assert result.route_label is None
    if mode == "failed":
        assert result.status is HarnessResultStatus.FAILED


@pytest.mark.parametrize(("mode", "label", "output"), [
    ("overflow", None, None),
    ("length", None, None),
    ("reselect", "ask", "new work"),
    ("threshold", "done", "work for done"),
])
def test_compaction_retries_scope_route_to_the_final_attempt(tmp_path, mode, label, output):
    result = run_turn(tmp_path, f"compact-{mode}")
    assert result.status is HarnessResultStatus.COMPLETED
    assert result.route_outcome == ("next" if label else "done")
    assert result.route_label == label
    if output:
        assert result.output == output


@pytest.mark.parametrize("changes", [
    {"status": "interrupted", "output": "", "error": "interrupted"},
    {"status": "failed", "output": "", "error": "failure"},
    {"recipient": "another"},
    {"delivery_id": "another"},
    {"delivery_id": "another", "message_ids": ("another",)},
    {"message_ids": ("delivery-1", "another")},
    {"output": "recovered"},
])
def test_only_the_same_successful_streaming_result_preserves_an_explicit_choice(changes):
    from mobe.core.runtime.harness.streaming.process import terminal_result
    from mobe.core.runtime.harness.streaming.protocol import project_completion

    item = delivery("delivery-1", "test")
    result = HarnessResult(
        item.delivery_id, item.recipient, HarnessResultStatus.COMPLETED,
        output="handoff", route_outcome="next", route_label="ask",
    )
    projected = project_completion(result)
    assert projected.to_payload() == {
        "deliveryId": item.delivery_id, "recipient": item.recipient,
        "status": "completed", "output": "handoff",
    }
    single = replace(projected, message_ids=(item.delivery_id,))
    assert terminal_result(single) == replace(result, message_ids=(item.delivery_id,))
    changed = replace(projected, **changes)
    final = terminal_result(changed)
    assert final.route_label is None
    assert final.route_outcome == "done"
    assert final.status.value == changed.status
    assert final.output == changed.output
    assert final.error == changed.error


@pytest.mark.parametrize(("label", "message"), [("push", "work"), ("done", "  ")])
def test_invalid_route_cannot_override_successful_output(label, message):
    from mobe.core.runtime.harness.streaming.protocol import routed_turn
    from mobe.core.runtime.ports.interface import TurnRoute

    item = delivery("delivery-1", "test")
    answer = HarnessResult(
        item.delivery_id, item.recipient, HarnessResultStatus.COMPLETED, output="answer"
    )
    result = routed_turn(item, answer, TurnRoute(item.delivery_id, label, message))
    assert result.route_outcome == "done"
    assert result.route_label is None
    assert result.output == "answer"


@pytest.mark.parametrize("changes", [
    {"managed": False},
    {"notice": True},
    {"workflow": True},
    {"hook_request": True},
    {"message_ids": ("delivery-1", "another"), "batch_cursor": "cursor"},
])
def test_route_cannot_affect_another_message_or_a_special_delivery(tmp_path, changes):
    result = run_turn(tmp_path, "done", **changes)
    assert result.route_outcome == "done"
    assert result.route_label is None
