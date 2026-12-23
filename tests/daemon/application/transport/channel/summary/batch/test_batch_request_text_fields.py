"""Text of all batch fields is handled the same way in a batch request."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
import mobe.cli.runtime.entry  # noqa: F401
from mobe.core.domain.messaging.inbox import InboxService
from mobe.core.domain.messaging.inbox.contracts.api import DeliveryLifecycle, InboxMessage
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
