"""Text of all batch fields is handled the same way in a batch request."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
import mobe.cli.runtime.entry  # noqa: F401
from mobe.core.domain.messaging.inbox import InboxService
from mobe.core.domain.messaging.inbox.batch import render
from mobe.core.domain.messaging.inbox.contracts.api import DeliveryLifecycle, InboxMessage
from mobe.core.edge.api.mcp import ClaudeChannelDriver, WakeCoordinator, WakeTarget
from mobe.kernel import agent_uri_actor
from ...support import (
    LoopbackTransport,
    _close_application_domains as _close_application_domains,
    durable_application,
    register_member,
)
from .test_pending_batch import (
    _isolated_daemon_environment as _isolated_daemon_environment,
    _message,
    _reader,
    _seed,
    _seed_notice,
    _wire_batch_error,
)

GROUP = "g.vfsyhl6pse7re5hvmjh6witzje"
SPECIAL = "text \ud800"
SHOWN = "text \ufffd"
ORDERS = {
    "between": ("first", "special", "last"),
    "leading": ("special", "first", "last"),
    "alone": ("special",),
}


def _special(reader: str, text: str) -> InboxMessage:
    member = agent_uri_actor(reader)
    body = {
        "message": text,
        "origin": {
            "via": text,
            "provider": text,
            "sender": {"kind": text, "platformId": text, "displayName": text},
        },
        "groupMessageId": "gm-1",
        "mentions": [member],
        "replyTo": {"messageId": text, "from": member, "excerpt": text},
    }
    return replace(
        _message(message_id="special", recipient=reader),
        sender="user:op",
        intent="reply",
        conversation_id=GROUP,
        payload=json.dumps(body).encode(),
    )


def _ask(app, method: str, **params: object) -> dict[str, object]:  # type: ignore[no-untyped-def]
    answer = _wire_batch_error(
        app,
        request_id="request",
        params={"actor": "reader", "sessionRef": "session-1", **params},
        method=method,
    )
    assert "error" not in answer, answer["error"]["code"]
    return answer["result"]


def _batch(app) -> list[str]:  # type: ignore[no-untyped-def]
    result = _ask(app, "message.pending.batch")
    result["delivery"]["text"].encode("utf-8")
    return [item["messageId"] for item in result["items"]]


def _arranged(app, order: str, text: str) -> None:  # type: ignore[no-untyped-def]
    for position, name in enumerate(ORDERS[order], start=1):
        if name == "special":
            message = _special(_reader(app), text)
            assert app._inbox.receive(message).accepted  # noqa: SLF001
        else:
            _seed(app, message_id=name, created_at_ms=position)


def _reopen(app, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    app._inbox.close()  # noqa: SLF001
    transport = LoopbackTransport()
    inbox = InboxService(tmp_path / "inbox.sqlite3", transport)
    transport.service = inbox
    app._inbox = inbox  # noqa: SLF001


@pytest.mark.parametrize("order", sorted(ORDERS))
def test_request_answers_with_every_member(tmp_path: Path, order: str) -> None:
    app = durable_application(tmp_path)
    register_member(app, "reader")
    _arranged(app, order, SPECIAL)

    first = _batch(app)
    assert sorted(first) == sorted(ORDERS[order])

    _seed(app, message_id="later", created_at_ms=9)
    assert _batch(app) == [*first, "later"]

    _reopen(app, tmp_path)
    try:
        result = _ask(app, "message.pending.batch")
        assert [item["messageId"] for item in result["items"]] == [*first, "later"]
        assert SHOWN in result["delivery"]["text"]
        assert _ask(app, "message.read_body", messageId="special")["message"] == SHOWN
        stored = {
            row.message_id: row.payload
            for row in app._inbox.pending_messages(_reader(app))  # noqa: SLF001
        }
        assert stored["special"] == _special(_reader(app), SPECIAL).payload
        assert app._inbox.dlq_count() == 0  # noqa: SLF001
        for name in (*first, "later"):
            assert app._inbox.ack(_reader(app), name).acknowledged  # noqa: SLF001
        assert _batch(app) == []
    finally:
        app._inbox.close()  # noqa: SLF001


def test_request_keeps_the_order_of_the_members(tmp_path: Path) -> None:
    orders = []
    for name, text in (("special", SPECIAL), ("ordinary", "text")):
        home = tmp_path / name
        home.mkdir()
        app = durable_application(home)
        register_member(app, "reader")
        _arranged(app, "between", text)
        orders.append(_batch(app))

    assert orders[0] == orders[1] == ["special", "first", "last"]


def test_request_answers_with_a_system_notice(tmp_path: Path) -> None:
    app = durable_application(tmp_path)
    register_member(app, "reader")
    _seed(app, message_id="first", created_at_ms=1)
    payload = json.dumps(
        {
            "message": SPECIAL,
            "systemNotice": True,
            "origin": {"via": SPECIAL, "provider": SPECIAL},
        }
    ).encode()
    notice = replace(
        _message(
            message_id="notice",
            recipient=_reader(app),
            sender="system:mobe:node-1",
            intent="system",
            created_at_ms=2,
        ),
        lifecycle=DeliveryLifecycle.ONLINE_ONLY,
        payload=payload,
    )
    assert app._inbox.receive_system_notice(notice)  # noqa: SLF001

    result = _ask(app, "message.pending.batch")

    assert sorted(item["messageId"] for item in result["items"]) == ["first", "notice"]
    assert SHOWN in result["delivery"]["text"]


def test_request_writes_the_same_text_to_the_spill_file(tmp_path: Path) -> None:
    app = durable_application(tmp_path)
    register_member(app, "reader")
    _arranged(app, "between", SPECIAL)
    _seed(app, message_id="long", body="b" * 20_000, created_at_ms=9)

    result = _ask(app, "message.pending.batch")

    delivery = result["delivery"]
    assert delivery["mode"] == "spill"
    spilled = Path(delivery["spillPath"]).read_bytes()
    assert SHOWN in spilled.decode("utf-8")
    assert SHOWN in delivery["text"]
    assert delivery["spillBytes"] == len(spilled)
    assert delivery["spillSha256"] == hashlib.sha256(spilled).hexdigest()
    assert [item["messageId"] for item in result["items"]] == [
        "special", "first", "last", "long",
    ]


@pytest.mark.parametrize("options", [(), ("--json",)])
def test_command_prints_every_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: tuple[str, ...]
) -> None:
    app = durable_application(tmp_path)
    register_member(app, "reader")
    _arranged(app, "between", SPECIAL)
    monkeypatch.setattr(
        _cli_support,
        "_daemon_request",
        lambda method, _params, **_kwargs: _ask(app, method),
    )

    result = CliRunner().invoke(
        _cli_root_app, ["message", "batch", "--from", _reader(app), *options]
    )

    assert result.exit_code == 0, result.output
    text = json.loads(result.stdout)["delivery"]["text"] if options else result.stdout
    assert SHOWN in text
    assert all(f"messageId: {name}\n" in text for name in ORDERS["between"])


@pytest.mark.parametrize(
    ("moment", "shown"),
    [
        (2**63 - 1, "(unknown)"),
        (253402300800000, "(unknown)"),
        (-(2**63), "(unknown)"),
        (-62135596800000, "0001-01-01T00:00:00.000Z"),
        (253402300799999, "9999-12-31T23:59:59.999Z"),
    ],
)
def test_batch_displays_recorded_time(tmp_path: Path, moment: int, shown: str) -> None:
    app = durable_application(tmp_path)
    register_member(app, "reader")
    _seed(app, message_id="first", created_at_ms=1)
    _seed(app, message_id="special", created_at_ms=moment)
    _seed(app, message_id="last", created_at_ms=3)

    result = _ask(app, "message.pending.batch")

    assert [row["messageId"] for row in result["items"]] == ["first", "special", "last"]
    assert [row["createdAtMs"] for row in result["items"]] == [1, moment, 3]
    text = result["delivery"]["text"]
    assert text.count(f"createdAt: {shown}\n") == 1
    assert "createdAt: 1970-01-01T00:00:00.001Z\n" in text
    assert "body-special" in text
    assert all(app._inbox.has_fetched(name) for name in ("first", "special", "last"))


@pytest.mark.parametrize("selected", [(0,), (2,), (4,), (0, 4), (0, 1, 2, 3, 4)])
@pytest.mark.parametrize("mode", ["inline", "spill"])
def test_batch_displays_and_settles_each_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    selected: tuple[int, ...], mode: str,
) -> None:
    monkeypatch.setenv("MOBE_INBOX_BATCH_INLINE_BYTES", "1024" if mode == "spill" else "16384")
    app = durable_application(tmp_path)
    register_member(app, "reader")
    names = ("first", "second", "middle", "fourth", "last")
    selected_names = {names[index] for index in selected}
    for name in names:
        body = f"body-{name}" * (3000 if name in selected_names else 1)
        _seed(app, message_id=name, body=body)
    render_body = render._escape
    calls = []

    def display(value: str) -> str:
        for name in selected_names:
            if value.startswith(f"body-{name}"):
                calls.append(name)
                raise RuntimeError(f"private exception text: {value}")
        return render_body(value)

    with monkeypatch.context() as fault:
        fault.setattr(render, "_escape", display)
        result = _ask(app, "message.pending.batch")

    assert sorted(calls) == sorted(selected_names)
    assert [row["messageId"] for row in result["items"]] == list(names)
    assert all(app._inbox.has_fetched(name) for name in names)
    delivery = result["delivery"]
    assert delivery["mode"] == mode
    notice = delivery["text"]
    full = notice
    if mode == "spill":
        spilled = Path(delivery["spillPath"]).read_bytes()
        assert delivery["spillBytes"] == len(spilled) > result["inlineLimitBytes"]
        assert delivery["spillSha256"] == hashlib.sha256(spilled).hexdigest()
        assert all(row["body"] is None for row in result["items"])
        full = spilled.decode("utf-8")
    else:
        assert len(full.encode("utf-8")) <= result["inlineLimitBytes"]
    for name in names:
        assert full.count(f"messageId: {name}\n") == 1
        assert notice.count(f"messageId: {name}\n") == 1
        assert (f"summary-{name}" in full) == (name not in selected_names)
        assert (
            f"Content cannot be displayed. Read it with harness_read_body(\"{name}\")." in notice
        ) == (name in selected_names)
    records = [record for record in caplog.records if record.name == render.__name__]
    assert sorted(record.getMessage() for record in records) == sorted(
        f"Inbox item display unavailable messageId={name} errorType=RuntimeError"
        for name in selected_names
    )
    assert all(record.exc_info is None for record in records)

    _reopen(app, tmp_path)
    try:
        with monkeypatch.context() as fault:
            fault.setattr(render, "_escape", display)
            replay = _ask(app, "message.pending.batch", cursor=result["cursor"])
        assert replay["cursor"] == result["cursor"]
        assert replay["items"] == result["items"]
        assert replay["delivery"] == delivery
        if mode == "spill":
            assert Path(delivery["spillPath"]).read_bytes() == spilled

        publications: list[tuple[Path, bytes]] = []
        replace_file = os.replace

        def publish(source, destination, *args, **kwargs):
            target = Path(destination)
            if mode == "spill" and target.parent == Path(delivery["spillPath"]).parent:
                assert not target.exists()
                assert Path(delivery["spillPath"]).read_bytes() == spilled
                publications.append((target, Path(source).read_bytes()))
            return replace_file(source, destination, *args, **kwargs)

        with monkeypatch.context() as seam:
            seam.setattr(os, "replace", publish)
            recovered = _ask(app, "message.pending.batch", cursor=result["cursor"])
        assert recovered["cursor"] == result["cursor"]
        assert [item["messageId"] for item in recovered["items"]] == list(names)
        new_delivery = recovered["delivery"]
        new_text = new_delivery["text"]
        if new_delivery["mode"] == "spill":
            new_bytes = Path(new_delivery["spillPath"]).read_bytes()
            assert new_delivery["spillBytes"] == len(new_bytes)
            assert new_delivery["spillSha256"] == hashlib.sha256(new_bytes).hexdigest()
            new_text = new_bytes.decode("utf-8")
        assert "Content cannot be displayed." not in new_text
        assert all(f"body-{name}" in new_text for name in names)
        if mode == "spill":
            assert new_delivery["mode"] == "spill"
            assert new_delivery["spillPath"] != delivery["spillPath"]
            assert publications == [(Path(new_delivery["spillPath"]), new_bytes)]
            assert Path(delivery["spillPath"]).read_bytes() == spilled
        for name in selected_names:
            body = _ask(app, "message.read_body", messageId=name)["message"]
            assert body == f"body-{name}" * 3000
        for name in names:
            assert app._inbox.ack(_reader(app), name).acknowledged
        _seed(app, message_id="later")
        successor = _ask(app, "message.pending.batch", afterCursor=result["cursor"])
        assert [row["messageId"] for row in successor["items"]] == ["later"]
        assert app._inbox.ack(_reader(app), "later").acknowledged
        assert _batch(app) == []
    finally:
        app._inbox.close()


@pytest.mark.anyio
async def test_channel_delivers_the_prepared_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = durable_application(tmp_path)
    register_member(app, "reader")
    _seed(app, message_id="first")
    _seed(app, message_id="second")
    header = render._item_header

    def display(item, index, total):
        if item.message_id == "first":
            raise ValueError("private exception text")
        return header(item, index, total)

    class Channel:
        def __init__(self):
            self.contents = []

        async def notify(self, method, params):
            assert method == "notifications/claude/channel"
            self.contents.append(params["content"])

    monkeypatch.setattr(render, "_item_header", display)
    result = _ask(app, "message.pending.batch")
    channel = Channel()
    target = WakeTarget(cwd=str(tmp_path), command=("claude",))
    wake = WakeCoordinator({"reader": target}, ClaudeChannelDriver(channel))
    assert wake.enqueue_batch(
        "reader", cursor=result["cursor"],
        message_ids=tuple(item["messageId"] for item in result["items"]),
        text=result["delivery"]["text"],
    )

    await wake.dispatch_due()

    assert channel.contents == [result["delivery"]["text"]]
    assert 'Read it with harness_read_body("first").' in channel.contents[0]
    assert "body-second" in channel.contents[0]
    assert "body-first" not in channel.contents[0]


def test_batch_displays_the_notice_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = durable_application(tmp_path)
    register_member(app, "reader")
    _seed_notice(app, message_id="notice", text="notice text")
    header = render._item_header

    def display(item, index, total):
        if item.kind == "notice":
            raise ValueError("private exception text")
        return header(item, index, total)

    monkeypatch.setattr(render, "_item_header", display)
    result = _ask(app, "message.pending.batch")

    text = result["delivery"]["text"]
    assert 'Read the summary for "notice" in message.pending.list.' in text
    assert "notice text" not in text
    (notice,) = _ask(app, "message.pending.list")["messages"]
    assert notice["messageId"] == "notice"
    assert notice["summary"] == "notice text"
    assert _ask(app, "message.ack", messageId="notice")["acknowledged"]
    assert _batch(app) == []
