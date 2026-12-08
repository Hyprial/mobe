"""UC01 records the existing installation for the manual UC09 cutover rehearsal."""

from __future__ import annotations

import json
import re
from pathlib import Path

from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkSdkError
from mobe.core.edge.adapters.storage.user_delivery.ledger import UserDeliveryLedger
from mobe.core.runtime.ports.interface import UserDeliveryRequest
from mobe.core.domain.cells.user_agent import is_user_agent
from mobe.core.domain.messaging.user_delivery.receiver import ReceiverUserDelivery
from mobe.identity import UserStore, read_home_binding
from tests.daemon.acceptance.acceptance_support import session
from tests.daemon.conversations.bypass.bypass_support import stored
from tests.support.golden.app import (
    ADAPTER,
    FROZEN_MS,
    ALPHA,
    OWNER,
    OWNER_USER,
    build_golden_daemon,
    close_golden_daemon,
    release_determinism,
)
from tests.support.identity.cell_push import bind_user_agent, edit_gateway, fail_chats

from .historical_delivery import archive, check_archived_bodies, install_databases, install_segments
from .installed_home import installed_grants, installed_identity


SAMPLES = Path(__file__).resolve().parents[3] / "fixtures" / "user_cell" / "uc01"


def check_sample(name: str, actual: dict) -> None:
    assert actual == json.loads((SAMPLES / f"{name}.json").read_text(encoding="utf-8"))


def delivered_installation(root, monkeypatch) -> None:
    home = root / "home"
    install_databases(home)
    install_segments(home)
    daemon = build_golden_daemon(root, monkeypatch, bypass=False, links=False, user_agent=True)
    try:
        _check_delivered(daemon.app)
        assert not daemon.gateway.calls and not daemon.user_delivery.requests
    finally:
        close_golden_daemon(daemon.app)
        release_determinism()


def _check_delivered(app) -> None:
    inventory = installed_identity(app.mobe_home)
    inventory["effectiveGrantIds"] = installed_grants(app.mobe_home)
    normal = app.handle("agent.list", {})["agents"]
    retained = app.agents.list()
    inventory["registry"] = {
        "visible": sorted(r["actor"] for r in normal),
        "includingHidden": sorted(record.actor for record in retained),
        "userAgents": [
            {
                "actor": record.actor,
                "userActor": app.handle("agent.get", {"name": record.uri})["agent"]["userActor"],
            }
            for record in retained
            if is_user_agent(record)
        ],
    }
    original = archive()
    edit_gateway(app, defaultRoute=original["defaultRoute"])
    delivery, push = original["delivery"], original["push"]
    message_id = delivery["messageId"]
    assert push["messageId"] == message_id
    [entry] = app.handle("message.history", {**session(ALPHA), "conversationId": delivery["conversationId"]})["entries"]
    assert (entry["messageId"], entry["from"], entry["to"], entry["message"]) == (
        message_id, ALPHA, OWNER_USER, "body uc01-delivered ☃",
    )
    [receipt] = app.handle("message.status", {**session(ALPHA), "messageId": message_id})["records"]
    assert receipt == original["status"]
    assert (receipt["state"], receipt["reason"], receipt["idempotencyKey"]) == (
        "fetched", "ACK_RECEIVED", "key-uc01-delivered:user:op:0",
    )
    rows = stored(app, message_id)
    sources = check_archived_bodies(app.mobe_home, message_id)
    check_sample(
        "delivered",
        {
            "inventory": inventory,
            "request": {
                "from": ALPHA,
                "to": [OWNER_USER],
                "idempotencyKey": "key-uc01-delivered",
            },
            "delivery": {
                key: delivery[key]
                for key in (
                    "target",
                    "messageId",
                    "conversationId",
                    "accepted",
                    "queued",
                    "pushed",
                    "via",
                )
            },
            "queues": {
                name: {"sender": row["sender"], "recipient": row["recipient"]}
                for name, row in rows.items()
            },
            "historySources": sources,
            "perTarget": push["targets"],
        },
    )


def produce_unknown_installation(booted, monkeypatch) -> None:
    app = booted.app
    bind_user_agent(app, ADAPTER)
    fail_chats(
        booted.daemon.gateway,
        monkeypatch,
        {"oc_dm_chat": LarkSdkError("no message id")},
    )
    path = app.mobe_home / "state" / "user-deliveries.json"
    request = UserDeliveryRequest(
        message_id="m-uc01-unknown",
        idempotency_key="uc01-unknown",
        owner=OWNER,
        sender="agent:peer:node-2:helper",
        message="sample",
        conversation_id="conv-uc01-unknown",
    )
    first = ReceiverUserDelivery(
        node_id=app.node_id,
        owns=app._accepts_owner_copy,
        ledger=UserDeliveryLedger(path),
        owner_push=app._push_owner_copy,
    )
    result = first.handle(request)
    reopened = UserDeliveryLedger(path)
    assert (
        reopened.by_message_id(request.message_id)
        == result
        == reopened.get(request.idempotency_key)
    )
    replay = ReceiverUserDelivery(
        node_id=app.node_id,
        owns=app._accepts_owner_copy,
        ledger=reopened,
        owner_push=app._push_owner_copy,
    ).handle(request)
    [push] = booted.logs.named("send.user_push")
    assert (
        push["messageId"]
        == replay.message_id
        == result.message_id
        == request.message_id
    )
    check_sample(
        "unknown",
        {
            "request": {
                "from": request.sender,
                "target": OWNER_USER,
                "conversationId": request.conversation_id,
                "idempotencyKey": request.idempotency_key,
                "messageId": request.message_id,
            },
            "receipt": {
                "accepted": result.accepted,
                "code": result.code,
                "definitelyNotSent": result.definitely_not_sent,
                "nativeMessageId": result.native_message_id,
                "replayDuplicate": replay.duplicate,
            },
            "pushAttempts": len(booted.daemon.gateway.calls),
            "perTarget": push["targets"],
            "queueTables": sorted(stored(app, result.message_id)),
        },
    )


def unknown_installation(booted) -> None:
    """Reopen the original unknown receipt emitted by the pinned UC01 installation."""
    app = booted.app
    sample = json.loads((SAMPLES / "unknown.json").read_text(encoding="utf-8"))
    request = sample["request"]
    path = app.mobe_home / "state" / "user-deliveries.json"
    assert not path.exists()
    original = (SAMPLES / "unknown-install" / path.name).read_bytes()
    with path.open("xb") as stream:
        stream.write(original)
    ledger = UserDeliveryLedger(path, clock_ms=lambda: FROZEN_MS)
    receipt = ledger.get(request["idempotencyKey"])
    assert receipt and ledger.by_message_id(request["messageId"]) == receipt
    assert receipt.message_id == request["messageId"]
    assert {
        "accepted": receipt.accepted,
        "code": receipt.code,
        "definitelyNotSent": receipt.definitely_not_sent,
        "nativeMessageId": receipt.native_message_id,
        "replayDuplicate": receipt.duplicate,
    } == sample["receipt"]
    assert sorted(stored(app, receipt.message_id)) == sample["queueTables"]
    assert not booted.daemon.gateway.calls
    assert path.read_bytes() == original


def guest_installation(home: Path) -> str:
    home.mkdir(mode=0o700)
    store_path = home / "state" / "users.sqlite3"
    users = UserStore(store_path, mobe_home=home)
    try:
        created = users.add_user(kind="guest", nickname=OWNER, confirmed_by=OWNER)
    finally:
        users.close()
    users = UserStore(store_path, mobe_home=home)
    try:
        guest = users.get_user(created.user_key)
        assert guest is not None and re.fullmatch(r"guest-[0-9a-f]{8}", guest.user_key)
        check_sample(
            "guest",
            {
                "kind": guest.kind,
                "nickname": guest.nickname,
                "owner": guest.owner,
                "keyShape": "guest-<8 hex>",
                "homeBinding": read_home_binding(home),
            },
        )
    finally:
        users.close()
    return created.user_key
