"""Pins of today's headless handoff; the explicit command must not move them.

These pass before the explicit command exists and must keep passing after it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.composition.cell_delivery.headless import HeadlessCellDelivery
from mobe.core.app.runtime import DaemonEventBridge
from mobe.core.domain.messaging.inbox import InboxService
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus

from .support import CELL, CODER, NODE, REVIEWER, ROUTER, TEAM, open_inbox, pending_ids, row, snapshot


class _Harnesses:
    def __init__(self) -> None:
        self.results: list[HarnessResult] = []
        self.dispatched: list[Any] = []

    def drain_results(self) -> tuple[HarnessResult, ...]:
        drained, self.results = tuple(self.results), []
        return drained

    def dispatch(self, envelope: object) -> bool:
        self.dispatched.append(envelope)
        return True

    def streaming_actors(self) -> tuple[str, ...]:
        return ("team",)


def _port() -> HeadlessCellDelivery:
    return HeadlessCellDelivery(
        lambda worker: CELL if worker in {"team", TEAM} else None,
        lambda _cell_id: snapshot(),
    )


def _bridge(tmp_path: Path, inbox: InboxService) -> tuple[DaemonEventBridge, _Harnesses]:
    harnesses = _Harnesses()
    bridge = DaemonEventBridge(
        state_dir=tmp_path,
        node_id=NODE,
        desired_state=DesiredStateStore(tmp_path / "desired-state.json"),
        transport=object(),  # type: ignore[arg-type]
        inbox=inbox,
        harnesses=harnesses,  # type: ignore[arg-type]
        presence=None,  # type: ignore[arg-type]
        delivery=None,  # type: ignore[arg-type]
        cell_delivery=_port(),
        harness_actor_uri=lambda name: f"agent:op:{NODE}:{name}",
    )
    return bridge, harnesses


def _finish_first_hop(bridge: DaemonEventBridge, harnesses: _Harnesses) -> Any:
    harnesses.results.append(
        HarnessResult(
            "m-1",
            TEAM,
            HarnessResultStatus.COMPLETED,
            output="last text of the turn",
            route_outcome="next",
            route_label="code",
        )
    )
    bridge._complete_harness_results()
    return harnesses.dispatched[-1]


def test_the_last_text_reaches_the_next_member_in_memory_only(tmp_path: Path) -> None:
    inbox = open_inbox(tmp_path)
    try:
        assert inbox.receive(row("m-1", TEAM, intent="event")).accepted
        bridge, harnesses = _bridge(tmp_path, inbox)
        envelope = _finish_first_hop(bridge, harnesses)
        assert envelope.stamp.member == "coder"
        assert envelope.hop_index == 1
        assert envelope.input.message == "last text of the turn"
        assert envelope.input.delivery_id.startswith("m-1::hop::1::")
        assert pending_ids(inbox, TEAM) == ["m-1"]
        for member in (ROUTER, CODER, REVIEWER):
            assert pending_ids(inbox, member) == []
    finally:
        inbox.close()


def test_the_final_member_settles_the_original_row(tmp_path: Path) -> None:
    inbox = open_inbox(tmp_path)
    try:
        assert inbox.receive(row("m-1", TEAM, intent="event")).accepted
        bridge, harnesses = _bridge(tmp_path, inbox)
        envelope = _finish_first_hop(bridge, harnesses)
        harnesses.results.append(
            HarnessResult(
                envelope.delivery_id,
                envelope.recipient,
                HarnessResultStatus.COMPLETED,
                output="done",
            )
        )
        bridge._complete_harness_results()
        assert pending_ids(inbox, TEAM) == []
    finally:
        inbox.close()


def test_a_restart_forgets_the_hop_and_keeps_only_the_original(tmp_path: Path) -> None:
    inbox = open_inbox(tmp_path)
    try:
        assert inbox.receive(row("m-1", TEAM, intent="event")).accepted
        bridge, harnesses = _bridge(tmp_path, inbox)
        _finish_first_hop(bridge, harnesses)
    finally:
        inbox.close()
    reopened = open_inbox(tmp_path)
    try:
        restarted, _ = _bridge(tmp_path, reopened)
        assert not getattr(restarted, "_active_cell_hops", {})
        assert pending_ids(reopened, TEAM) == ["m-1"]
        assert pending_ids(reopened, CODER) == []
    finally:
        reopened.close()


@pytest.mark.parametrize("actor", [ROUTER, CODER, REVIEWER, TEAM])
def test_the_read_gate_refuses_every_actor_that_is_not_the_published_entry(actor: str) -> None:
    assert _port().interactive_admission(actor) is None


def test_the_read_gate_admits_an_entry_published_under_its_own_address() -> None:
    port = HeadlessCellDelivery(
        lambda worker: CELL if worker == TEAM else None,
        lambda _cell_id: snapshot(entry=TEAM, members=(TEAM, "coder")),
    )
    admitted = port.interactive_admission(TEAM)
    assert admitted is not None
    assert (admitted.cell_id, admitted.member) == (CELL, TEAM)
    assert port.interactive_admission(CODER) is None
