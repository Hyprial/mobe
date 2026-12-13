"""Shared helpers for the bound User Cell recipient tests."""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from mobe.identity import OIDC_IDENTITY_MODE
from tests.daemon.conversations.bypass.bypass_support import Booted, boot, recorded
from tests.support.golden.app import OWNER, OWNER_UID

BOUND_TARGET = "user:u." + OWNER_UID
TEST_ISSUER = "https://issuer.test"

__all__ = [
    "BOUND_TARGET",
    "boot_with_bound_owner",
    "boot_with_user_agent",
    "conversation_entries",
    "pin_owner",
    "operator_send",
    "record_ends",
    "user_agent_id_address",
]


def pin_owner(app: Any, monkeypatch: pytest.MonkeyPatch, owner: str = OWNER) -> Path:
    monkeypatch.setattr(app, "owner", owner)
    monkeypatch.setattr(app, "user_id", OWNER_UID)
    monkeypatch.setattr(app, "user_issuer", TEST_ISSUER)
    settings = app.mobe_home / "settings.json"
    data = json.loads(settings.read_text()) if settings.exists() else {}
    data.update(owner=owner, userId=OWNER_UID, identityMode=OIDC_IDENTITY_MODE, identityIssuer=TEST_ISSUER,
                homeAccount={"issuer": TEST_ISSUER, "owner": owner, "userId": OWNER_UID})
    settings.write_text(json.dumps(data))
    return settings


def boot_with_bound_owner(golden_daemon: Any, monkeypatch: pytest.MonkeyPatch, *, user_agent: bool = False) -> Booted:
    return boot(partial(golden_daemon, bound_owner=True), monkeypatch, user_agent=user_agent)


def boot_with_user_agent(golden_daemon: Any, monkeypatch: pytest.MonkeyPatch) -> Booted:
    """``bypass_support.boot`` with the owner's user agent on this node."""

    return boot(golden_daemon, monkeypatch, user_agent=True)


def send_bound_ipc(app: Any, params: dict[str, Any]) -> dict[str, Any]:
    return app.handle("message.send", {**params, "to": [BOUND_TARGET]}, _trusted_message_origin="ipc")


def _send_bound_local(app: Any, params: dict[str, Any]) -> dict[str, Any]:
    return app._send_local_user_message(BOUND_TARGET, params)


@pytest.fixture(params=[_send_bound_local, send_bound_ipc], ids=["internal", "ipc"])
def bound_sender(request):
    """Exercise each supported entry point for the bound recipient with the same assertions."""
    return request.param


def user_agent_id_address(app: Any, machine: str | None = None) -> str:
    """The id-form address of *app*'s own user agent, under *machine* when given.

    The golden daemon mints name-form record URIs, so the id form is composed
    from the record's registry-minted ``agent_id``.
    """

    from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
    from mobe.kernel import canonical_agent_uri

    agent = app.agents.get(USER_AGENT_NAME)
    assert agent is not None
    return canonical_agent_uri(app.owner, machine or app.node_id, agent.agent_id)


def operator_send(
    app: Any, to: str, key: str, *, text: str = "from the owner", sender: str = "user:op",
) -> dict[str, Any]:
    """One ``message.send`` from the specified operator principal."""

    return app.handle(
        "message.send",
        {
            "from": sender,
            "to": [to],
            "summary": f"summary {key}",
            "message": text,
            "idempotencyKey": f"key-{key}",
        },
    )


def record_ends(app: Any, message_id: str) -> set[tuple[str, str, str]]:
    """``(source, sender, recipient)`` of every record line of one message."""

    return {
        (str(line["source"]), str(line["sender"]), str(line["recipient"]))
        for line in recorded(app)
        if line.get("messageId") == message_id
    }


def conversation_entries(
    app: Any, participant: str, legacy: str, *, origin: str | None = "ipc"
) -> list[dict[str, Any]]:
    """Every entry of *participant*'s conversations under the send-side id *legacy*.

    ``message.history`` (retired 2026-12-10) read one send-side conversation
    whole; ``conversations.history`` reads one cell per pair of ends, so this
    reads each listed cell of that id and merges them in page order.
    """

    caller = {"from": participant}
    heads = app.handle(
        "conversations.list", caller, _trusted_message_origin=origin
    )["conversations"]
    entries = [
        entry
        for head in heads
        if head["legacyConversationId"] == legacy
        for entry in app.handle(
            "conversations.history",
            {**caller, "conversationId": head["conversationId"], "limit": 200},
            _trusted_message_origin=origin,
        )["entries"]
    ]
    return sorted(entries, key=lambda entry: (entry["createdAtMs"], entry["messageId"]))
