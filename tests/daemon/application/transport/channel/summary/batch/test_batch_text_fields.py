"""Text of all batch fields is handled the same way by the renderer."""

from __future__ import annotations

from dataclasses import fields, replace
import hashlib
import inspect
from pathlib import Path

import pytest

from mobe.core.domain.messaging.inbox.batch import (
    BatchItem,
    BatchSnapshot,
    render_full,
    render_scalar_notice,
    render_scalar_summary,
    render_spill,
)
from mobe.core.domain.messaging.inbox.batch import render as batch_render
from mobe.core.domain.messaging.inbox.batch.contract import BatchBounds
from mobe.core.domain.messaging.inbox.batch.service import _render_response

GROUP = "g.vfsyhl6pse7re5hvmjh6witzje"
SPECIAL = "text \ud800"
SHOWN = "text \ufffd"
ORDINARY = "text \U0001f600 \u4e2d\u6587 \u00e9"
NOT_SENDER_TEXT = {"kind", "created_at_ms", "body_bytes", "cls", "expected_action"}
NOT_RENDERED = {"payload", "display_error"}
VALUES = {
    "message_id": lambda text: text,
    "delivery_id": lambda text: text,
    "conversation_id": lambda text: text,
    "sender": lambda text: text,
    "recipient": lambda text: text,
    "intent": lambda text: text,
    "summary": lambda text: text,
    "body": lambda text: text,
    "origin": lambda text: {"via": text},
    "group_quote": lambda text: (text, text),
}
NOTICE = {
    "sender": "system:mobe:node-1",
    "recipient": "agent:op:node-1:reader",
    "text": "notice",
}
SUMMARY = {
    "message_id": "m-1",
    "sender": "agent:op:node-1:driver",
    "recipient": "agent:op:node-1:reader",
    "intent": "request",
    "summary": "summary",
}


def _item(message_id: str, /, **changes: object) -> BatchItem:
    item = BatchItem(
        message_id=message_id,
        delivery_id=message_id,
        conversation_id="conversation",
        sender="agent:op:node-1:driver",
        recipient="agent:op:node-1:reader",
        intent="request",
        kind="message",
        created_at_ms=1,
        summary="summary",
        body="body",
        body_bytes=4,
        origin={"via": "daemon"},
        cls="request",
        expected_action="reply",
    )
    return replace(item, **changes)


def _snapshot(field: str, text: str) -> BatchSnapshot:
    items = (_item("first"), _item("special", **{field: VALUES[field](text)}), _item("last"))
    return BatchSnapshot(
        actor="agent:op:node-1:reader",
        cursor="cursor",
        items=items,
        bounds=BatchBounds(3, 0, 0),
        total_body_bytes=12,
    )


def _spill(snapshot: BatchSnapshot) -> str:
    return render_spill(
        snapshot, spill_path=Path("/spill"), spill_bytes=1, spill_sha256="0"
    )


def test_every_batch_item_field_is_listed() -> None:
    assert {field.name for field in fields(BatchItem)} == (
        VALUES.keys() | NOT_SENDER_TEXT | NOT_RENDERED
    )


def test_every_scalar_field_is_listed() -> None:
    assert set(inspect.signature(render_scalar_notice).parameters) == (
        NOTICE.keys() | {"created_at_ms"}
    )
    assert set(inspect.signature(render_scalar_summary).parameters) == (
        SUMMARY.keys() | {"body_bytes"}
    )


@pytest.mark.parametrize("render", [render_full, _spill])
@pytest.mark.parametrize("field", sorted(VALUES))
def test_text_of_each_field_is_rendered_the_same_way(field: str, render) -> None:  # type: ignore[no-untyped-def]
    text = render(_snapshot(field, SPECIAL))

    assert text.encode("utf-8").decode("utf-8") == text
    assert text == render(_snapshot(field, SHOWN))


@pytest.mark.parametrize("render", [render_full, _spill])
@pytest.mark.parametrize("field", sorted(VALUES))
def test_ordinary_text_is_kept(field: str, render) -> None:  # type: ignore[no-untyped-def]
    text = render(_snapshot(field, ORDINARY))
    shown = render is render_full or field not in {"body", "group_quote"}

    assert (ORDINARY in text) is shown
    assert text.replace(ORDINARY, "text") == render(_snapshot(field, "text"))


def test_group_line_is_rendered_the_same_way() -> None:
    snapshot = _snapshot("message_id", SPECIAL)
    items = tuple(replace(item, conversation_id=GROUP) for item in snapshot.items)

    assert SHOWN in render_full(replace(snapshot, items=items))


@pytest.mark.parametrize("limit", [1024, 1024 * 1024])
@pytest.mark.parametrize("field", sorted(VALUES))
def test_response_is_built_for_each_field(
    tmp_path: Path, field: str, limit: int
) -> None:
    snapshot = _snapshot(field, SPECIAL)

    response = _render_response(
        snapshot, limit_bytes=limit, actor_home=tmp_path, epoch="epoch"
    )

    delivery = response["delivery"]
    delivery["text"].encode("utf-8")
    assert [row["messageId"] for row in response["items"]] == [
        item.message_id for item in snapshot.items
    ]
    assert delivery["mode"] == ("spill" if limit == 1024 else "inline")
    if delivery["mode"] == "spill":
        spilled = Path(delivery["spillPath"]).read_bytes()
        assert spilled.decode("utf-8") == render_full(snapshot)
        assert delivery["spillBytes"] == len(spilled)
        assert delivery["spillSha256"] == hashlib.sha256(spilled).hexdigest()


@pytest.mark.parametrize("field", sorted(NOTICE))
def test_scalar_notice_is_rendered_the_same_way(field: str) -> None:
    text = render_scalar_notice(**{**NOTICE, field: SPECIAL}, created_at_ms=1)

    assert text == render_scalar_notice(**{**NOTICE, field: SHOWN}, created_at_ms=1)
    assert SHOWN in text


@pytest.mark.parametrize("field", sorted(SUMMARY))
def test_scalar_summary_is_rendered_the_same_way(field: str) -> None:
    text = render_scalar_summary(**{**SUMMARY, field: SPECIAL}, body_bytes=1)

    assert text == render_scalar_summary(**{**SUMMARY, field: SHOWN}, body_bytes=1)
    assert SHOWN in text


@pytest.mark.parametrize("field", ["message_id", "sender"])
@pytest.mark.parametrize(
    ("value", "label_value"),
    [("identifier\n\r\x7f\ud800", "identifier\\n\\r\\u007f\\ud800"), (b"identifier", "b'identifier'"), (123, "123"), (None, "None")],
)
def test_display_preserves_item_identifiers(
    field: str, value: object, label_value: str, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    snapshot = _snapshot(field, "test")
    snapshot = replace(snapshot, items=(snapshot.items[0], replace(snapshot.items[1], **{field: value}), snapshot.items[2]))
    header = batch_render._item_header

    def display(item: BatchItem, index: int, total: int) -> list[str]:
        if getattr(item, field) == value:
            raise TypeError("private exception text")
        return header(item, index, total)

    monkeypatch.setattr(batch_render, "_item_header", display)
    text = render_full(snapshot)

    assert text == text.encode("utf-8").decode("utf-8")
    assert "messageId: first\n" in text
    assert "messageId: last\n" in text
    label = {"message_id": "messageId", "sender": "from"}[field]
    assert f"{label}: {label_value}\n" in text
    assert "Content cannot be displayed." in text
    assert "private exception text" not in caplog.text
    assert "\r" not in text


def test_display_preserves_control_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    class StopRendering(BaseException):
        pass

    def display(_value: str) -> str:
        raise StopRendering

    monkeypatch.setattr(batch_render, "_escape", display)
    with pytest.raises(StopRendering):
        render_full(_snapshot("sender", "driver"))
