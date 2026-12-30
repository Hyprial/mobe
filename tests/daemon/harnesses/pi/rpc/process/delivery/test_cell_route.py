"""A managed Pi may request one explicit connection for this turn only."""

from dataclasses import replace

import pytest

from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
from ..support import delivery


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
