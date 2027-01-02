"""Author-only block edits, history projections and immutable delivery digests."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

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
    deliver_row,
    group_daemon,
    make_group,
    messages,
    refused,
    reply,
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


@pytest.mark.parametrize("kind", ["message", "recap"])
def test_new_group_replies_quote_the_source_as_edited_when_posted(
    golden_daemon, monkeypatch, kind,
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    original = send(booted, group, "initial", key="source", kind=kind)["messageId"]
    early = send(booted, group, "early", "alpha", key="early", replyTo=original)
    booted.advance()
    revision = "第二版" * 60
    _edit(booted, OWNER, group, original, message=revision)
    if kind == "recap":
        _invoke(booted.app, "feed.blocks.publish", {
            **booted.caller(OWNER), "conversationId": group, "blockId": original, "published": True,
        })
    late = send(booted, group, "later", "alpha", key="later", replyTo=original)
    booted.advance()
    if kind == "recap":
        _invoke(booted.app, "feed.blocks.publish", {
            **booted.caller(OWNER), "conversationId": group, "blockId": original, "published": False,
        })
    _edit(booted, OWNER, group, original, message="third")
    retried = send(booted, group, "later", "alpha", key="later", replyTo=original)
    assert retried["messageId"] == late["messageId"]
    rows = {entry["messageId"]: entry for entry in messages(booted, group)}
    assert rows[original]["message"] == "third"
    assert rows[early["messageId"]]["replyTo"]["excerpt"] == "initial"
    assert rows[late["messageId"]]["replyTo"] == {
        "messageId": original, "from": OWNER, "excerpt": revision[:120],
    }


def test_reply_to_a_pending_group_row_uses_the_current_authors_edit(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    original = send(booted, group, "old", key="question", kind="recap")["messageId"]
    deliver_row(booted, group, original, "alpha", row_id="row-alpha")
    booted.advance()
    _edit(booted, OWNER, group, original, message="current")
    answer = reply(booted, "alpha", "row-alpha", "answer")
    rows = {entry["messageId"]: entry for entry in messages(booted, group)}
    assert rows[answer["replyMessageId"]]["replyTo"]["excerpt"] == "current"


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


def test_edit_rejects_a_stale_snapshot_version(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    recap = send(booted, group, "initial", OWNER, key="stale-edit", kind="recap", tags=["one"])
    block_id = recap["messageId"]

    first = _edit(
        booted, OWNER, group, block_id, message="first", tags=["first"], expectedEditedAtMs=None,
    )
    second = _edit(
        booted, OWNER, group, block_id, message="second", tags=["second"],
        expectedEditedAtMs=first["editedAtMs"],
    )
    assert second["message"] == "second" and second["tags"] == ["second"]

    with pytest.raises(DaemonRequestError) as stale:
        _edit(
            booted, OWNER, group, block_id, message="stale", tags=["stale"], expectedEditedAtMs=first["editedAtMs"],
        )
    assert stale.value.code == ipc_errors.INVALID_ARGUMENT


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


def test_session_editor_rejects_unbound_agent_uri(golden_daemon, monkeypatch) -> None:
    from mobe.core.app.application.messaging.inbox_surface.blocks import edit_own_block_as_agent

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    recap = send(booted, group, "original", "alpha", key="alpha-only", kind="recap")
    with pytest.raises(TypeError, match="agent_uri"):
        edit_own_block_as_agent(
            booted.app, agent_uri=booted.address("alpha"), conversation_id=group,
            block_id=recap["messageId"], message="unbound edit",
        )
    assert messages(booted, group)[0]["message"] == "original"


def test_plugin_can_only_edit_as_the_agent_bound_to_the_active_turn(golden_daemon, monkeypatch) -> None:
    from dataclasses import replace

    from mobe.core.app.application.messaging.inbox_surface.blocks import edit_own_block_as_agent, read_block_edit
    from mobe.core.app.application.messaging.session_writes import conversation_port
    from mobe.core.app.session_plugins import SessionBlockPermissionError, SessionPluginHost
    from mobe.kernel import HookEvent

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    alpha = booted.address("alpha")
    beta = booted.address("beta")
    block_id = send(booted, group, "original", "alpha", key="owner-turn", kind="recap")["messageId"]
    completed = []

    class Writer:
        name = "recap"

        def on_turn_completed(self, turn, ctx):
            if turn.agent_id == beta:
                with pytest.raises(AttributeError):
                    ctx.agent_id = alpha
                with pytest.raises(SessionBlockPermissionError):
                    edit_own_block_as_agent(
                        booted.app, binding=replace(turn, agent_id=alpha),
                        block_id=block_id, message="replaced turn",
                    )
            with pytest.raises(SessionBlockPermissionError):
                ctx.edit_own_block(block_id=block_id, body="wrong target", covered_cursor=None)
            completed.append(turn)

    host = SessionPluginHost(plugins=(Writer(),), conversation_port=conversation_port(booted.app), inbox=booted.app._inbox)
    try:
        for seq, agent in enumerate((beta, alpha), 1):
            deliver_row(booted, group, None, "beta" if agent == beta else "alpha", row_id=f"route-{seq}")
            host.observe(HookEvent(
                event="turn.completed", kind="observe", emitted_at_ms=100, seq=seq, source="daemon.turns",
                actor=agent, payload={
                    "deliveryId": f"route-{seq}", "agent_uri": alpha, "conversation": group, "turnId": f"turn-{seq}", "sender": OWNER,
                    "startedAtMs": 80, "endedAtMs": 100, "status": "completed",
                },
            ))
            assert host.wait_idle(3.0)
            assert len(completed) == seq and completed[-1].agent_id == agent
            if agent == beta:
                assert messages(booted, group)[0]["message"] == "original"
                assert read_block_edit(booted.app, conversation_id=group, block_id=block_id) is None
        with pytest.raises(SessionBlockPermissionError):
            edit_own_block_as_agent(booted.app, binding=completed[-1], block_id=block_id, message="expired")
        [result] = messages(booted, group)
        assert result["message"] == "original"
        assert read_block_edit(booted.app, conversation_id=group, block_id=block_id) is None
    finally:
        assert host.close(3.0)


def test_active_turn_posts_and_finds_its_own_recap(golden_daemon, monkeypatch) -> None:
    from mobe.core.app.application.messaging.session_writes import conversation_port
    from mobe.core.app.session_plugins import SessionPluginHost
    from mobe.kernel import HookEvent

    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    actor = boot.address("alpha")
    written = []

    class Writer:
        name = "recap"

        def on_turn_completed(self, turn, ctx):
            ctx.write_block(kind="recap", body="summary", covered_cursor="m1")
            written.append(ctx.own_block("recap"))

    host = SessionPluginHost(plugins=(Writer(),), conversation_port=conversation_port(boot.app), inbox=boot.app._inbox)
    try:
        deliver_row(boot, group, None, "alpha", row_id="seed")
        host.observe(HookEvent(
            event="turn.completed", kind="observe", emitted_at_ms=100, seq=1, source="daemon.turns",
            actor=actor, payload={
                "deliveryId": "seed", "conversation": group, "turnId": "first", "sender": OWNER,
                "startedAtMs": 80, "endedAtMs": 100, "status": "completed",
            },
        ))
        assert host.wait_idle(3.0)
        [own] = written
        [row] = messages(boot, group, "beta")
        assert own.block_id == row["blockId"] and own.author == actor
        assert own.covered_cursor == "m1" and own.plugin_name == "recap"
        assert row["message"] == "summary" and row["author"] == boot.agent_id("alpha")
        assert "coveredCursor" not in row and "pluginName" not in row
        from mobe.core.domain.messaging.interface import read_blocks
        from tests.daemon.conversations.group_messages.group_message_support import handle

        placement = boot.app._conversation_placement
        space = placement.write_space(placement.authority())

        def positions():
            values = read_blocks(boot.fs, space, group)
            return [json.loads(v) for v in values.values() if '"coveredCursor"' in v]

        [initial] = positions()
        assert initial["pluginName"] == "recap" and initial["coveredCursor"] == "m1"
        assert initial["blockId"] == own.block_id and "message" not in initial
        handle(boot, "conversations.block.edit", "alpha", conversationId=group, blockId=own.block_id, message="manual")
        [edit] = positions()
        assert edit["coveredCursor"] == "m1" and edit["message"] == "manual"
        assert edit["pluginName"] == "recap"
    finally:
        assert host.close(3.0)


def test_only_confirmed_source_interactions_are_recap_input():
    from mobe.core.domain.messaging.interface import recap_input_allowed

    item = {"messageId": "speech", "kind": "message", "message": "hello", "messageClass": "interaction",
            "conversationId": "group", "from": "author", "to": "group"}

    def allowed(row):
        return recap_input_allowed(
            row, source="group", members={"author", "reader"}, reader="reader", plugin_written=False,
        )

    assert allowed(item)
    assert not allowed({k: v for k, v in item.items() if k != "messageClass"})
    for change in (
        {"messageClass": None}, {"messageClass": "private"}, {"messageClass": "unknown"},
        {"messageClass": "system"}, {"kind": "tool"}, {"kind": "recap"}, {"bodyOmitted": "redacted"},
        {"system": {}}, {"message": ""}, {"from": "outsider"}, {"conversationId": "other"},
    ):
        assert not allowed(item | change)
    assert not recap_input_allowed(
        item, source="group", members={"author", "reader"}, reader="reader", plugin_written=True,
    )


def test_real_recap_messages_exclude_removed_speakers(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.session_writes import conversation_port
    from mobe.core.app.session_plugins import SessionPluginHost
    from mobe.kernel import HookEvent

    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    send(boot, group, "former member", "beta", key="before")
    send(boot, group, "still present", key="owner")
    boot.call("conversations.members.remove", conversationId=group, memberId=boot.agent_id("beta"), idempotencyKey="rm")
    seen = []

    class Reader:
        name = "recap"

        def on_turn_completed(self, turn, ctx):
            seen.extend(row.body for row in ctx.new_visible_messages())

    host = SessionPluginHost(plugins=(Reader(),), conversation_port=conversation_port(boot.app), inbox=boot.app._inbox)
    try:
        deliver_row(boot, group, None, "alpha", row_id="present")
        host.observe(HookEvent("turn.completed", "observe", 100, 1, "daemon.turns",
                               actor=boot.address("alpha"), payload={
                                   "deliveryId": "present", "conversation": group, "turnId": "t1", "status": "completed",
                               }))
        assert host.wait_idle(3)
        assert seen == ["still present"]
    finally:
        assert host.close()


def test_recap_reader_sees_only_the_confirmed_direct_pair(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.session_writes import conversation_port
    from mobe.core.app.session_plugins import SessionPluginHost
    from mobe.kernel import HookEvent

    boot = record_daemon(golden_daemon, monkeypatch)
    did = boot.send(ALPHA, BETA, "design", "included")
    boot.send(GAMMA, BETA, "design", "excluded")
    boot.settle()
    seen = []

    class Reader:
        name = "recap"

        def on_turn_completed(self, turn, ctx):
            seen.extend(row.body for row in ctx.new_visible_messages())

    host = SessionPluginHost(plugins=(Reader(),), conversation_port=conversation_port(boot.app), inbox=boot.app._inbox)
    try:
        host.observe(HookEvent("turn.completed", "observe", 100, 1, "daemon.turns",
                               actor=BETA, payload={
                                   "deliveryId": did, "conversation": "design", "turnId": "t1", "sender": ALPHA, "status": "completed",
                               }))
        assert host.wait_idle(3)
        assert seen == ["body included"]
    finally:
        assert host.close()
