"""The explicit handoff over a real application and a real inbox file.

Only the cell snapshot is a stand-in: it is a fixed published value, because the
cell actor is not what these tests are about.  Session checks, addresses, the
local delivery entry and the acknowledgement are the product's own.  A restart
closes the inbox file and opens it again behind the same application object, so
it proves what the file keeps, not a whole daemon start.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.composition.cell_delivery.headless import HeadlessCellDelivery
from mobe.core.app.runtime.cell_results.handoff import (
    HANDOFF_FIELD,
    hand_off_cell_work,
    handed_member,
    handoff_message_id,
)
from mobe.core.domain.cells.actor.contracts import CellActorState
from mobe.core.domain.cells.actor.snapshot import CellActorSnapshot
from mobe.core.domain.messaging.inbox import InboxService, MemoryDeliveryTransport
from mobe.core.domain.messaging.inbox.links.local_link import LocalFirstDeliveryTransport
from mobe.core.edge.api.request_catalog.message.handoff import BINDING, HANDOFF_REFUSALS
from mobe.core.edge.api.request_catalog.registry import MethodRegistry
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.application.transport.channel.support import (
    _close_application_domains as _close_application_domains,
    durable_application,
)
from tests.support.members import bring_member_online

from .support import ASKER, CELL, CODER, NODE, REVIEWER, ROUTER, TEAM, open_inbox, pending_ids, row, snapshot

SESSIONS = {ROUTER: "s-router", CODER: "s-coder", REVIEWER: "s-reviewer"}
OWN_SESSION = "s-team"


@dataclass
class World:
    app: Any
    tmp_path: Path
    cell: CellActorSnapshot

    @property
    def agent_address(self) -> str:
        return str(self.app.agents.get("team").uri)

    @property
    def inbox(self) -> InboxService:
        return self.app._inbox

    def connect(self, inbox: InboxService) -> None:
        transport = LocalFirstDeliveryTransport(
            MemoryDeliveryTransport(),
            origin_node=NODE,
            local_node_id=NODE,
            local_owner="op",
        )
        transport.bind_receiver(inbox.receive)
        self.app._inbox = inbox
        self.app._local_delivery = transport

    def restart(self) -> None:
        self.inbox.close()
        self.connect(open_inbox(self.tmp_path))

    def params(self, actor: str, message_id: str, label: str, text: str) -> dict[str, Any]:
        return {
            "from": actor,
            "sessionRef": SESSIONS.get(actor, OWN_SESSION),
            "messageId": message_id,
            "label": label,
            "message": text,
        }

    def hand_off(
        self, actor: str, message_id: str, label: str = "code", text: str = "please build"
    ) -> dict[str, Any]:
        return hand_off_cell_work(self.app, self.params(actor, message_id, label, text))

    def refused(self, *args: Any, **kwargs: Any) -> str:
        with pytest.raises(DaemonRequestError) as raised:
            self.hand_off(*args, **kwargs)
        assert raised.value.code == ipc_errors.INVALID_ARGUMENT
        return raised.value.data["reason"]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    app = durable_application(tmp_path, actors=("team",))
    for member in ("router", "coder", "reviewer"):
        address = bring_member_online(app, "team", f"s-{member}", member=member)
        assert address == f"{TEAM}@{member}"
    built = World(app, tmp_path, snapshot())
    app._cell_delivery = HeadlessCellDelivery(
        lambda worker: CELL if worker == built.agent_address else None,
        lambda _cell_id: built.cell,
        lambda actor: handed_member(app, actor),
    )
    built.restart()
    assert built.inbox.receive(row("m-1", ROUTER)).accepted
    yield built
    built.inbox.close()


def _stored(world: World, message_id: str) -> Any:
    found = world.inbox.harness_failure_original(message_id)
    assert found is not None
    return found


def test_the_next_member_gets_its_own_durable_row(world: World) -> None:
    answer = world.hand_off(ROUTER, "m-1")
    next_id = handoff_message_id("m-1")
    assert answer == {
        "ok": True,
        "messageId": "m-1",
        "handoffId": next_id,
        "to": CODER,
        "hop": 1,
        "duplicate": False,
        "sourceSettled": True,
    }
    assert pending_ids(world.inbox, ROUTER) == []
    assert pending_ids(world.inbox, CODER) == [next_id]
    source, handed = _stored(world, "m-1"), _stored(world, next_id)
    assert handed.sender == source.sender == ASKER
    assert handed.conversation_id == source.conversation_id
    assert handed.intent == source.intent
    body = json.loads(handed.payload)
    assert body["message"] == "please build"
    assert body["origin"] == {"via": "session"}
    assert body[HANDOFF_FIELD] == {
        "sourceMessageId": "m-1",
        "rootMessageId": "m-1",
        "hop": 1,
        "label": "code",
    }


def test_the_chain_continues_from_the_handed_row(world: World) -> None:
    first = world.hand_off(ROUTER, "m-1")["handoffId"]
    second = world.hand_off(CODER, first, "review", "please review")
    assert (second["to"], second["hop"]) == (REVIEWER, 2)
    record = json.loads(_stored(world, second["handoffId"]).payload)[HANDOFF_FIELD]
    assert record["rootMessageId"] == "m-1"
    assert record["sourceMessageId"] == first


def test_sending_twice_delivers_once(world: World) -> None:
    first = world.hand_off(ROUTER, "m-1")
    again = world.hand_off(ROUTER, "m-1")
    assert again == {**first, "duplicate": True}
    assert pending_ids(world.inbox, CODER) == [first["handoffId"]]


def test_a_repeat_after_the_next_member_finished_delivers_nothing(world: World) -> None:
    first = world.hand_off(ROUTER, "m-1")
    assert world.inbox.ack(CODER, first["handoffId"]).acknowledged
    assert world.hand_off(ROUTER, "m-1") == {**first, "duplicate": True}
    assert pending_ids(world.inbox, CODER) == []


def test_a_repeat_ignores_a_changed_cell(world: World) -> None:
    first = world.hand_off(ROUTER, "m-1")
    world.cell = snapshot(entry="reviewer", connections=())
    assert world.hand_off(ROUTER, "m-1") == {**first, "duplicate": True}


@pytest.mark.parametrize("change", [{"label": "other"}, {"text": "something else"}])
def test_a_repeat_with_other_content_is_refused(world: World, change: dict[str, str]) -> None:
    first = world.hand_off(ROUTER, "m-1")
    assert world.refused(ROUTER, "m-1", **change) == "already_handed_off"
    assert pending_ids(world.inbox, CODER) == [first["handoffId"]]


def test_a_restart_between_the_two_writes_loses_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("the daemon stopped here")

    next_id = handoff_message_id("m-1")
    with monkeypatch.context() as patch:
        patch.setattr(world.app, "acknowledge_message", stop)
        with pytest.raises(RuntimeError, match="stopped here"):
            world.hand_off(ROUTER, "m-1")
    world.restart()
    assert pending_ids(world.inbox, ROUTER) == ["m-1"]
    assert pending_ids(world.inbox, CODER) == [next_id]
    answer = world.hand_off(ROUTER, "m-1")
    assert (answer["duplicate"], answer["sourceSettled"]) == (True, True)
    assert pending_ids(world.inbox, ROUTER) == []
    assert pending_ids(world.inbox, CODER) == [next_id]


def test_a_stop_before_the_first_write_leaves_the_work_with_its_holder(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop(_message: Any) -> bool:
        raise RuntimeError("the daemon stopped here")

    with monkeypatch.context() as patch:
        patch.setattr(world.app._local_delivery, "deliver", stop)
        with pytest.raises(RuntimeError, match="stopped here"):
            world.hand_off(ROUTER, "m-1")
    world.restart()
    assert pending_ids(world.inbox, ROUTER) == ["m-1"]
    assert pending_ids(world.inbox, CODER) == []
    assert world.hand_off(ROUTER, "m-1")["duplicate"] is False


@pytest.mark.parametrize("actor", [CODER, REVIEWER])
def test_a_member_without_the_work_is_refused(world: World, actor: str) -> None:
    assert world.refused(actor, "m-1") == "not_current_hop"
    assert pending_ids(world.inbox, ROUTER) == ["m-1"]


def test_a_later_member_cannot_hand_on_a_row_it_was_not_handed(world: World) -> None:
    assert world.inbox.receive(row("m-direct", CODER)).accepted
    assert world.refused(CODER, "m-direct", "review") == "not_current_hop"


def test_an_acknowledged_row_can_no_longer_be_handed_on(world: World) -> None:
    assert world.inbox.ack(ROUTER, "m-1").acknowledged
    assert world.refused(ROUTER, "m-1") == "not_current_hop"


def test_a_copied_handoff_field_does_not_make_a_holder(world: World) -> None:
    real = _stored(world, world.hand_off(ROUTER, "m-1")["handoffId"])
    forged = replace(
        real, message_id="m-forged", recipient=REVIEWER, idempotency_key="forged"
    )
    assert world.inbox.receive(forged).accepted
    foreign = replace(
        real,
        message_id=handoff_message_id("m-far"),
        recipient=REVIEWER,
        idempotency_key="cell-handoff:m-far",
        origin_node="node-far",
        payload=real.payload.replace(b'"sourceMessageId":"m-1"', b'"sourceMessageId":"m-far"'),
    )
    assert world.inbox.receive(foreign).accepted
    for message_id in ("m-forged", foreign.message_id):
        assert world.refused(REVIEWER, message_id, "redo") == "not_current_hop"
    assert world.app._cell_delivery.interactive_admission(REVIEWER) is None


def test_the_member_session_is_required(world: World) -> None:
    params = world.params(ROUTER, "m-1", "code", "please build")
    for changed in ({"sessionRef": "s-coder"}, None):
        attempt = {**params, **changed} if changed else {
            key: value for key, value in params.items() if key != "sessionRef"
        }
        with pytest.raises(DaemonRequestError) as raised:
            hand_off_cell_work(world.app, attempt)
        assert raised.value.code == ipc_errors.STALE_SESSION
    assert pending_ids(world.inbox, CODER) == []


@pytest.mark.parametrize(
    ("cell", "label", "reason"),
    [
        (snapshot(), "unknown", "no_next_member"),
        (snapshot(state=CellActorState.EMPTY), "code", "cell_not_ready"),
        (snapshot(state=CellActorState.RETIRED), "code", "cell_retired"),
    ],
)
def test_a_cell_that_cannot_route_changes_nothing(
    world: World, cell: CellActorSnapshot, label: str, reason: str
) -> None:
    world.cell = cell
    assert world.refused(ROUTER, "m-1", label) == reason
    assert pending_ids(world.inbox, ROUTER) == ["m-1"]
    assert pending_ids(world.inbox, CODER) == []


def test_an_unknown_label_follows_fail_open_like_the_headless_hop(world: World) -> None:
    world.cell = snapshot(fail_open="reviewer")
    assert world.hand_off(ROUTER, "m-1", "unknown")["to"] == REVIEWER


def test_a_member_without_a_terminal_is_not_given_work(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(world.app, "_interactive_member_actors", lambda: frozenset({ROUTER}))
    assert world.refused(ROUTER, "m-1") == "next_member_unavailable"
    assert pending_ids(world.inbox, ROUTER) == ["m-1"]
    assert pending_ids(world.inbox, CODER) == []


def test_workflow_work_is_not_handed_on(world: World) -> None:
    assert world.inbox.receive(row("workflow-1", ROUTER)).accepted
    assert world.refused(ROUTER, "workflow-1") == "workflow_work"


def test_the_agents_own_member_uses_the_agent_address(world: World) -> None:
    own = world.agent_address
    world.cell = snapshot(
        entry=own,
        members=(own, "coder"),
        connections=(replace(snapshot().connections[0], from_member=own),),
    )
    assert bring_member_online(world.app, "team", OWN_SESSION) == own
    assert world.inbox.receive(row("m-own", own)).accepted
    assert world.hand_off(own, "m-own")["to"] == CODER


def test_only_the_member_holding_the_work_may_read_it(world: World) -> None:
    admit: Callable[[str], Any] = world.app._cell_delivery.interactive_admission
    assert [admit(actor) for actor in (ROUTER, CODER, REVIEWER, world.agent_address)] == [None] * 4
    next_id = world.hand_off(ROUTER, "m-1")["handoffId"]
    held = admit(CODER)
    assert held is not None
    assert (held.cell_id, held.member) == (CELL, "coder")
    assert [admit(actor) for actor in (ROUTER, REVIEWER, world.agent_address)] == [None] * 3

    read = {"messageId": next_id}
    for actor in (ROUTER, REVIEWER):
        with pytest.raises(DaemonRequestError) as raised:
            world.app.read_message_body(
                "message.read_body", {"from": actor, "sessionRef": SESSIONS[actor], **read}
            )
        assert raised.value.code == ipc_errors.MESSAGE_BODY_UNAVAILABLE
    answer = world.app.read_message_body(
        "message.read_body", {"from": CODER, "sessionRef": SESSIONS[CODER], **read}
    )
    assert "please build" in json.dumps(answer)

    world.hand_off(CODER, next_id, "review", "please review")
    assert admit(CODER) is None
    assert admit(REVIEWER) is not None


def test_a_member_that_left_the_cell_loses_the_right_to_read(world: World) -> None:
    world.hand_off(ROUTER, "m-1")
    world.cell = snapshot(members=("router", "reviewer"))
    assert world.app._cell_delivery.interactive_admission(CODER) is None


def test_the_request_binding_keeps_every_refusal_code(world: World) -> None:
    registry = MethodRegistry.from_bindings((BINDING,))
    registry.verify()
    world.app.hand_off_cell_work = lambda params, origin: hand_off_cell_work(
        world.app, params, origin
    )

    def invoke(actor: str, **change: Any) -> Any:
        params = {**world.params(actor, "m-1", "code", "please build"), **change}
        return registry.invoke(
            world.app, "message.handoff", params, trusted_message_origin="ipc"
        )

    with pytest.raises(DaemonRequestError) as raised:
        invoke(CODER)
    assert (raised.value.code, raised.value.data) == (
        ipc_errors.INVALID_ARGUMENT,
        {"reason": "not_current_hop"},
    )
    with pytest.raises(DaemonRequestError) as raised:
        invoke(ROUTER, label=" ")
    assert raised.value.data["reason"] in HANDOFF_REFUSALS
    with pytest.raises(DaemonRequestError) as raised:
        invoke(ROUTER, sessionRef="s-gone")
    assert raised.value.code == ipc_errors.STALE_SESSION
    assert invoke(ROUTER)["to"] == CODER
