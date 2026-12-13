"""Author-only block editing for direct and group conversations (Slice 3).

Pins external ``conversations.block.edit`` and the internal plugin own-edit
port ``edit_own_block_as_agent`` on both direct (``c.``) and group (``g.``)
conversations, verifying author-only checks, history projection updates,
optional internal plugin metadata isolation, and preservation of immutable
direct body release digests.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from mobe.core.app.application.messaging.inbox_surface.blocks import (
    edit_own_block_as_agent,
    read_block_edit,
    read_block_edits,
)
from mobe.core.domain.messaging.conversations import (
    BlockStore,
    ConversationBodies,
    RecordRef,
    block_path,
)
from mobe.core.domain.messaging.delivery import BodyRef, SOURCE_INBOX
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.document.document_support import caller, cell_of, record_daemon
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER,
    group_daemon,
    make_group,
    messages,
    refused,
    send,
)
from tests.support.golden.app import ALPHA, BETA, GAMMA, golden_daemon as golden_daemon


def _invoke(app: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
    return METHOD_REGISTRY.invoke(app, method, params)


def _send_direct(
    booted: Any, sender: str, target: str, conversation: str, text: str, *, key: str,
    kind: str | None = None, tags: list[str] | None = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        **({"from": OWNER} if sender == OWNER else caller(sender)),
        "to": [target], "summary": text, "message": text,
        "conversationId": conversation, "idempotencyKey": key,
    }
    if kind is not None:
        params["kind"] = kind
    if tags is not None:
        params["tags"] = tags
    return booted.app.handle("message.send", params)


def _edit(booted: Any, who: str, conv: str, block_id: str, **fields: Any) -> dict[str, Any]:
    ident = booted.caller(who) if hasattr(booted, "caller") else ({"from": OWNER} if who == OWNER else caller(who))
    return _invoke(booted.app, "conversations.block.edit", {**ident, "conversationId": conv, "blockId": block_id, **fields})


def test_group_block_edit_by_human_and_agent_is_author_only(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    owner_msg = send(booted, group, "initial human msg", OWNER, key="owner-msg-1")
    owner_recap = send(booted, group, "initial human recap", OWNER, key="owner-recap-1", kind="recap", tags=["v1"])
    agent_recap = send(booted, group, "initial agent recap", "alpha", key="agent-recap-1", kind="recap", tags=["draft"])

    before = {e["messageId"]: e for e in messages(booted, group)}
    for mid in (owner_msg["messageId"], owner_recap["messageId"], agent_recap["messageId"]):
        assert "editedAtMs" not in before[mid]

    edited_msg = _edit(booted, OWNER, group, owner_msg["messageId"], message="revised human msg")
    assert edited_msg["kind"] == "message" and edited_msg["message"] == "revised human msg"
    assert "tags" not in edited_msg and isinstance(edited_msg["editedAtMs"], int)

    edited_recap = _edit(
        booted, OWNER, group, owner_recap["messageId"], message="revised human recap", tags=["v2", "release"]
    )
    assert edited_recap["kind"] == "recap" and edited_recap["tags"] == ["v2", "release"]

    edited_tags = _edit(booted, "alpha", group, agent_recap["messageId"], tags=["final"])
    assert edited_tags["message"] == "initial agent recap" and edited_tags["tags"] == ["final"]

    after = {e["messageId"]: e for e in messages(booted, group)}
    assert after[owner_msg["messageId"]]["message"] == "revised human msg"
    assert after[owner_msg["messageId"]]["editedAtMs"] == edited_msg["editedAtMs"]
    assert after[owner_recap["messageId"]]["message"] == "revised human recap"
    assert after[owner_recap["messageId"]]["tags"] == ["v2", "release"]
    assert after[owner_recap["messageId"]]["editedAtMs"] == edited_recap["editedAtMs"]
    assert after[agent_recap["messageId"]]["message"] == "initial agent recap"
    assert after[agent_recap["messageId"]]["tags"] == ["final"]
    assert after[agent_recap["messageId"]]["editedAtMs"] == edited_tags["editedAtMs"]

    cases = [
        (OWNER, group, agent_recap["messageId"], {"message": "nope"}, ipc_errors.CALLER_NOT_AUTHORIZED),
        ("alpha", group, owner_recap["messageId"], {"message": "nope"}, ipc_errors.CALLER_NOT_AUTHORIZED),
        ("gamma", group, owner_recap["messageId"], {"message": "nope"}, ipc_errors.CONVERSATION_NOT_MEMBER),
        (OWNER, group, "missing-block-id", {"message": "nope"}, ipc_errors.BLOCK_NOT_FOUND),
        (OWNER, "g." + "a" * 26, owner_recap["messageId"], {"message": "nope"}, ipc_errors.CONVERSATION_NOT_FOUND),
        (OWNER, group, owner_msg["messageId"], {"tags": ["bad"]}, ipc_errors.INVALID_ARGUMENT),
        (OWNER, group, owner_recap["messageId"], {}, ipc_errors.INVALID_ARGUMENT),
    ]
    for who, conv, bid, extra, expected_code in cases:
        assert refused(booted, "conversations.block.edit", who, conversationId=conv, blockId=bid, **extra).code == expected_code


def test_direct_block_edit_preserves_body_release_digest(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = record_daemon(golden_daemon, monkeypatch)
    sent = _send_direct(
        booted, ALPHA, BETA, "design-sync", "original direct recap",
        key="direct-recap-1", kind="recap", tags=["v1"],
    )
    cell = cell_of(ALPHA, BETA, "design-sync")
    booted.settle()

    space = booted.app._conversation_placement.write_space(OWNER)
    assert space is not None
    raw_before, _ = booted.fs.read_text(space, block_path(cell))
    base_record = json.loads(json.loads(raw_before)[sent["messageId"]])
    original_sha = base_record["payloadSha256"]

    edited = _edit(booted, ALPHA, cell, sent["messageId"], message="updated direct recap", tags=["v2"])
    assert edited["kind"] == "recap" and edited["message"] == "updated direct recap" and edited["tags"] == ["v2"]

    with pytest.raises(DaemonRequestError) as peer_denied:
        _edit(booted, BETA, cell, sent["messageId"], message="peer cannot edit")
    assert peer_denied.value.code == ipc_errors.CALLER_NOT_AUTHORIZED

    with pytest.raises(DaemonRequestError) as outsider_denied:
        _edit(booted, GAMMA, cell, sent["messageId"], message="stranger cannot edit")
    assert outsider_denied.value.code == ipc_errors.CONVERSATION_NOT_MEMBER

    booted.forget(sent["messageId"])
    [entry] = booted.history(BETA, cell)["entries"]
    assert entry["kind"] == "recap" and entry["message"] == "updated direct recap"
    assert entry["tags"] == ["v2"] and entry["editedAtMs"] == edited["editedAtMs"]

    store = BlockStore(fs=lambda: booted.fs, space_for=lambda _: space)
    ref = RecordRef(space, block_path(cell), base_record["key"]).encode()
    resolved = ConversationBodies(store).resolve(BodyRef(SOURCE_INBOX, 1, sent["messageId"], original_sha, ref))
    assert resolved is not None
    assert hashlib.sha256(resolved).hexdigest() == original_sha
    assert json.loads(resolved)["message"] == "original direct recap"


def test_internal_plugin_own_edit_port_stores_private_cursor_metadata(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    agent_uri = booted.app.agents.require("alpha").uri
    recap = send(booted, group, "turn 1 recap", "alpha", key="plugin-recap-1", kind="recap", tags=["auto"])
    owner_recap = send(booted, group, "owner recap", OWNER, key="plugin-owner-recap", kind="recap", tags=["human"])

    edited = edit_own_block_as_agent(
        booted.app, agent_uri=agent_uri, conversation_id=group, block_id=recap["messageId"],
        message="turn 2 recap", tags=["auto", "updated"], plugin_name="recap", plugin_cursor="1700000002000:msg-2",
    )
    assert edited["message"] == "turn 2 recap" and edited["tags"] == ["auto", "updated"]
    assert "pluginName" not in edited and "pluginCursor" not in edited

    stored_edit = read_block_edit(booted.app, conversation_id=group, block_id=recap["messageId"])
    assert stored_edit is not None
    assert stored_edit.plugin_name == "recap" and stored_edit.plugin_cursor == "1700000002000:msg-2"
    assert read_block_edits(booted.app, conversation_id=group) == {recap["messageId"]: stored_edit}

    projected = {e["messageId"]: e for e in messages(booted, group)}[recap["messageId"]]
    assert projected["message"] == "turn 2 recap" and projected["tags"] == ["auto", "updated"]
    assert projected["editedAtMs"] == edited["editedAtMs"]
    assert "pluginName" not in projected and "pluginCursor" not in projected

    with pytest.raises(DaemonRequestError) as wrong_author:
        edit_own_block_as_agent(
            booted.app, agent_uri=agent_uri, conversation_id=group, block_id=owner_recap["messageId"],
            message="cannot edit owner", plugin_name="recap", plugin_cursor="cursor-x",
        )
    assert wrong_author.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
