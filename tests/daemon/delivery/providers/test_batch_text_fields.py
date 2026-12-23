"""Text of all batch fields is handled the same way in a delivery."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re

import pytest

from mobe.core.app import DaemonEventBridge
from mobe.core.domain.messaging.inbox import (
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
)
from mobe.core.domain.messaging.inbox.batch import render
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.ports import HarnessResult, HarnessResultStatus
from mobe.core.runtime.ports.process.origin import (
    _ORIGIN_TEXT_FIELDS,
    ORIGIN_SENDER_FIELDS,
)
from mobe.kernel import DECLARED_HARNESSES, HarnessLaunchSpec, agent_uri_actor
from tests.identity.providers.lifecycle.availability.support import (
    WORKER,
    FakeHarnessFarm,
    _NullTransport,
    _request,
)
from tests.support.runtime.cell_delivery import AdmittingCellDelivery

GROUP = "g.vfsyhl6pse7re5hvmjh6witzje"
SPECIAL = "text \ud800"
SHOWN = "text \ufffd"
EVERY_FIELD = "every field"
ORIGIN = {
    "via": "adapter",
    "provider": "provider",
    "platformMessageId": "om-1",
    "platformCreatedAt": "1",
    "onBehalfOf": "user:op",
    "mechanism": "mechanism",
    "chatKind": "group",
}
SENDER = {"kind": "user", "platformId": "ou-1", "displayName": "Name"}
FIELDS = (
    "body.message",
    *(f"origin.{name}" for name in ORIGIN),
    *(f"sender.{name}" for name in SENDER),
    "quote.messageId",
    "quote.excerpt",
)
TICKS = 8
LATER_TICK = 4
ORDERS = {
    "between": ("first", "special", "last"),
    "leading": ("special", "first", "last"),
    "alone": ("special",),
}


class _Harnesses(FakeHarnessFarm):
    def __init__(self) -> None:
        super().__init__()
        self.envelopes: list[object] = []

    def dispatch(self, envelope: object) -> bool:
        accepted = super().dispatch(envelope)
        if accepted:
            self.envelopes.append(envelope)
        return accepted

    def drain_results(self):
        for result in self.results:
            self.enqueued.discard(result.delivery_id)
        return super().drain_results()


def _special(field: str, text: str) -> InboxMessage:
    """One stored message; the named field, or every field, holds the text."""

    def value(name: str, usual: str) -> str:
        return text if field in (name, EVERY_FIELD) else usual

    member = agent_uri_actor(WORKER)
    origin: dict[str, object] = {
        name: value(f"origin.{name}", usual) for name, usual in ORIGIN.items()
    }
    origin["sender"] = {
        name: value(f"sender.{name}", usual) for name, usual in SENDER.items()
    }
    body = {
        "message": value("body.message", "body"),
        "origin": origin,
        "groupMessageId": "gm-1",
        "mentions": [member],
        "replyTo": {
            "messageId": value("quote.messageId", "gm-0"),
            "from": member,
            "excerpt": value("quote.excerpt", "excerpt"),
        },
    }
    return replace(
        _request("special"),
        sender="user:op",
        intent="reply",
        conversation_id=GROUP,
        summary="special",
        payload=json.dumps(body).encode(),
    )


class _Run:
    """A real inbox store and reconcile pass; only the process edge is fake."""

    def __init__(self, tmp_path: Path, *, kind: str, actor_host) -> None:
        state_dir = tmp_path / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        self.inbox = InboxService(
            state_dir / "inbox.sqlite3", MemoryDeliveryTransport(), node_id="node-reg"
        )
        desired = DesiredStateStore(state_dir / "desired-state.json")
        desired.upsert_harness(
            HarnessLaunchSpec(harness=kind, name="squire", headless=True)
        )
        self.harnesses = _Harnesses()
        self.now = 1_000
        self.events: list[str] = []
        self.texts: dict[str, str] = {}
        self.kept: dict[str, bytes] = {}
        self.runtime = DaemonEventBridge(
            state_dir=state_dir,
            node_id="node-reg",
            desired_state=desired,
            transport=_NullTransport(),
            inbox=self.inbox,
            harnesses=self.harnesses,
            harness_actor_uri=lambda _name: WORKER,
            clock_ms=lambda: self.now,
            actor_host=actor_host,
            cell_delivery=AdmittingCellDelivery(),
            logger=lambda _level, _component, event, **_fields: self.events.append(event),
        )

    def receive(self, message: InboxMessage) -> None:
        assert self.inbox.receive(message).accepted

    def drive(self) -> list[str]:
        """Complete and acknowledge every offered turn; return the offered ids."""

        offered: list[str] = []
        self.runtime.start()
        for tick in range(TICKS):
            self.now += 60_000
            if tick == LATER_TICK:
                self.receive(_request("later", created_at_ms=self.now))
            seen = len(self.harnesses.envelopes)
            self.runtime.on_timer()
            for envelope in self.harnesses.envelopes[seen:]:
                delivery = envelope.input
                if delivery.batch_cursor is not None:
                    delivery.message.encode("utf-8")
                members = tuple(delivery.message_ids) or (delivery.delivery_id,)
                offered.extend(members)
                self.texts.update(dict.fromkeys(members, delivery.message))
                self.kept.update(
                    (row.message_id, row.payload)
                    for row in self.inbox.pending_messages(WORKER)
                )
                for message_id in members:
                    self.inbox.ack(WORKER, message_id)
                self.harnesses.results.append(
                    HarnessResult(
                        envelope.delivery_id,
                        WORKER,
                        HarnessResultStatus.COMPLETED,
                        output="done",
                        message_ids=tuple(delivery.message_ids),
                    )
                )
        return offered

    def close(self) -> None:
        self.runtime.stop()
        self.inbox.close()


def _arranged(run: _Run, order: str, field: str, text: str) -> None:
    for name in ORDERS[order]:
        run.receive(_special(field, text) if name == "special" else _request(name))


def _offered_with(
    tmp_path: Path, *, kind: str, field: str, order: str, text: str, actor_host
) -> tuple[list[str], str]:
    """What one full run offers, and the text that carried the special message."""

    run = _Run(tmp_path, kind=kind, actor_host=actor_host)
    try:
        _arranged(run, order, field, text)

        offered = run.drive()

        assert "harness.actor.failed" not in run.events
        assert run.inbox.pending_messages(WORKER) == ()
        assert run.inbox.harness_failure_settlement("special") is None
        assert run.inbox.dlq_count() == 0
        assert run.kept["special"] == _special(field, text).payload
        return offered, run.texts["special"]
    finally:
        run.close()


def _without_cursor(text: str) -> str:
    return re.sub(r"cursor=\S+", "cursor=", text)


def test_every_origin_field_is_listed() -> None:
    assert ORIGIN.keys() == _ORIGIN_TEXT_FIELDS | {"chatKind"}
    assert tuple(SENDER) == ORIGIN_SENDER_FIELDS


@pytest.mark.parametrize("order", sorted(ORDERS))
@pytest.mark.parametrize("kind", sorted(DECLARED_HARNESSES))
def test_text_of_all_fields_is_delivered_the_same_way(
    tmp_path: Path, kind: str, order: str, *, actor_host
) -> None:
    offered = [
        _offered_with(
            tmp_path / name, kind=kind, field=EVERY_FIELD, order=order,
            text=text, actor_host=actor_host,
        )[0]
        for name, text in (("special", SPECIAL), ("ordinary", "text"))
    ]

    assert offered[0] == offered[1]
    assert sorted(offered[0]) == sorted([*ORDERS[order], "later"])


@pytest.mark.parametrize("field", FIELDS)
def test_text_of_each_field_is_delivered_the_same_way(
    tmp_path: Path, field: str, *, actor_host
) -> None:
    (offered, special), (_, shown) = (
        _offered_with(
            tmp_path / name, kind="pi", field=field, order="between",
            text=text, actor_host=actor_host,
        )
        for name, text in (("special", SPECIAL), ("shown", SHOWN))
    )

    assert sorted(offered) == ["first", "last", "later", "special"]
    assert _without_cursor(special) == _without_cursor(shown)


def test_text_of_all_fields_is_delivered_after_reopening(
    tmp_path: Path, *, actor_host
) -> None:
    earlier = _Run(tmp_path, kind="pi", actor_host=actor_host)
    _arranged(earlier, "between", EVERY_FIELD, SPECIAL)
    earlier.close()

    run = _Run(tmp_path, kind="pi", actor_host=actor_host)
    try:
        offered = run.drive()

        assert sorted(offered) == ["first", "last", "later", "special"]
        assert SHOWN in run.texts["special"]
        assert run.kept["special"] == _special(EVERY_FIELD, SPECIAL).payload
        assert run.inbox.pending_messages(WORKER) == ()
    finally:
        run.close()


@pytest.mark.parametrize("kind", sorted(DECLARED_HARNESSES))
def test_harness_delivers_and_settles_each_member(
    tmp_path: Path, kind: str, monkeypatch: pytest.MonkeyPatch, *, actor_host,
) -> None:
    names = ("first", "middle", "last")
    earlier = _Run(tmp_path, kind=kind, actor_host=actor_host)
    try:
        earlier.receive(replace(_request("first"), created_at_ms=2**63 - 1))
        earlier.receive(replace(_special("body.message", SPECIAL), message_id="middle"))
        earlier.receive(_request("last"))
    finally:
        earlier.close()

    header = render._item_header

    def display(item, index, total):
        if item.message_id == "middle":
            raise ValueError("private exception text")
        return header(item, index, total)

    monkeypatch.setattr(render, "_item_header", display)
    run = _Run(tmp_path, kind=kind, actor_host=actor_host)
    try:
        assert sorted(run.drive()) == sorted((*names, "later"))
        assert "harness.actor.failed" not in run.events
        assert not run.inbox.pending_messages(WORKER)
        assert run.kept["middle"] == _special("body.message", SPECIAL).payload
        if kind == "jev":
            assert run.texts["middle"] == SHOWN
        else:
            assert "createdAt: (unknown)" in run.texts["first"]
            assert "Content cannot be displayed." in run.texts["middle"]
            assert run.texts["middle"].count("messageId: middle\n") == 1
            assert all(run.inbox.has_fetched(name) for name in (*names, "later"))
    finally:
        run.close()
