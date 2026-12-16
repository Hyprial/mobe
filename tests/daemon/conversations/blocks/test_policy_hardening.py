"""Policy hardening: races, redacted/bodyOmitted, author projection, pending & direct membership.

Pins policy-layer invariants atop bd01fb1e16:
- Partial edits re-fold inside ``update_blocks``'s pure callback without
  clobbering concurrent edits (including simulated stale-version callback retries).
- Concurrent member removal and publish-right revocation are re-checked inside
  ``update_blocks``'s callback before mutating the document.
- Redacted / ``bodyOmitted`` blocks refuse edits and ignore injected edit
  overlays on history projection.
- Mismatched ``edit.author`` overlays are ignored on both group and direct
  ``conversations.history`` projections.
- ``ORGFS_CONTENT_PENDING`` propagates as ``DAEMON_UNAVAILABLE`` from
  ``read_block_edit`` / ``read_block_edits`` instead of returning ``None``.
- Nonparticipant ``OWNER`` gets ``CONVERSATION_NOT_MEMBER`` on agent-agent
  direct chats and never reads or mutates direct conversations it is not in;
  participant ``OWNER`` manages direct publish rights on ``OWNER <-> agent``.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.app.application.messaging.inbox_surface.blocks import (
    read_block_edit,
    read_block_edits,
)
from mobe.core.domain.messaging.interface import (
    BlockEdit,
    edit_key,
    update_blocks,
)
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.runtime.ports.interface import StorageError
from mobe.kernel import DaemonRequestError, ORGFS_CONTENT_PENDING, ipc_errors
from tests.daemon.conversations.document.document_support import caller, cell_of, record_daemon
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER,
    group_daemon,
    make_group,
    messages,
    send,
)
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.support.golden.app import ALPHA, BETA, GAMMA, golden_daemon as golden_daemon


def _invoke(app: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
    return METHOD_REGISTRY.invoke(app, method, params)


def test_partial_edits_refold_under_update_blocks_lock_without_clobbering(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mobe.core.app.application.messaging.inbox_surface.blocks.policy as policy_mod

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    recap = send(booted, group, "v1 body", "alpha", key="race-edit-1", kind="recap", tags=["t1"])
    real_update = policy_mod.update_blocks
    injected = {"done": False}

    def racing_update(fs: Any, space: str, conversation_id: str, change: Any) -> Any:
        if not injected["done"]:
            injected["done"] = True
            _invoke(booted.app, "conversations.block.edit", {
                **booted.caller("alpha"), "conversationId": group,
                "blockId": recap["messageId"], "tags": ["t2", "synced"],
            })
            dry_run = dict(policy_mod.read_blocks(fs, space, conversation_id))
            change(dry_run)
        return real_update(fs, space, conversation_id, change)

    monkeypatch.setattr(policy_mod, "update_blocks", racing_update)
    edited = _invoke(booted.app, "conversations.block.edit", {
        **booted.caller("alpha"), "conversationId": group,
        "blockId": recap["messageId"], "message": "v2 body",
    })
    assert edited["message"] == "v2 body"
    assert edited["tags"] == ["t2", "synced"]
    stored = read_block_edit(booted.app, conversation_id=group, block_id=recap["messageId"])
    assert stored is not None
    assert stored.message == "v2 body" and stored.tags == ("t2", "synced")
    assert stored.plugin_name is None and stored.covered_cursor is None


def test_concurrent_removal_and_revoke_caught_inside_update_blocks_callback(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mobe.core.app.application.messaging.inbox_surface.blocks.policy as policy_mod

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    alpha_id = booted.agent_id("alpha")
    recap = send(booted, group, "alpha recap", "alpha", key="race-pub-1", kind="recap", tags=["eng"])
    _invoke(booted.app, "conversations.members.publish.set", {
        **booted.caller(OWNER), "conversationId": group, "memberId": alpha_id, "canPublish": True,
    })

    real_update = policy_mod.update_blocks
    state = {"mode": "revoke"}

    def racing_update(fs: Any, space: str, conversation_id: str, change: Any) -> Any:
        mode = state["mode"]
        state["mode"] = None
        if mode == "revoke":
            _invoke(booted.app, "conversations.members.publish.set", {
                **booted.caller(OWNER), "conversationId": group, "memberId": alpha_id, "canPublish": False,
            })
        elif mode == "remove":
            _invoke(booted.app, "conversations.members.remove", {
                **booted.caller(OWNER), "conversationId": group, "memberId": alpha_id, "idempotencyKey": "rm-race-1",
            })
        return real_update(fs, space, conversation_id, change)

    monkeypatch.setattr(policy_mod, "update_blocks", racing_update)
    with pytest.raises(DaemonRequestError) as revoked:
        _invoke(booted.app, "feed.blocks.publish", {
            **booted.caller("alpha"), "conversationId": group, "blockId": recap["messageId"], "published": True,
        })
    assert revoked.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert {e["messageId"]: e for e in messages(booted, group)}[recap["messageId"]]["published"] is False

    state["mode"] = "remove"
    with pytest.raises(DaemonRequestError) as removed_edit:
        _invoke(booted.app, "conversations.block.edit", {
            **booted.caller("alpha"), "conversationId": group,
            "blockId": recap["messageId"], "message": "late edit after removal",
        })
    assert removed_edit.value.code == ipc_errors.CONVERSATION_NOT_MEMBER
    assert read_block_edit(booted.app, conversation_id=group, block_id=recap["messageId"]) is None


def test_redacted_and_body_omitted_blocks_refuse_edit_and_ignore_injected_edit_overlay(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = record_daemon(golden_daemon, monkeypatch, redact=lambda d: None if b"secret" in d.body else d)
    sent = booted.app.handle("message.send", {
        **caller(ALPHA), "to": [BETA], "summary": "redacted recap", "message": "top secret recap",
        "kind": "recap", "tags": ["sec"], "conversationId": "redacted-conv", "idempotencyKey": "redacted-1",
    })
    cell = cell_of(ALPHA, BETA, "redacted-conv")
    booted.settle()
    booted.forget(sent["messageId"])

    with pytest.raises(DaemonRequestError) as refused_edit:
        _invoke(booted.app, "conversations.block.edit", {
            **caller(ALPHA), "conversationId": cell, "blockId": sent["messageId"], "message": "unredact attempt",
        })
    assert refused_edit.value.code == ipc_errors.INVALID_ARGUMENT

    space = booted.app._conversation_placement.write_space(OWNER)
    alpha_id = booted.app.agents.require("alpha").agent_id
    forged = BlockEdit(sent["messageId"], alpha_id, "bypassed redaction", 9999999999999, ("sec",))
    update_blocks(booted.fs, space, cell, lambda v: v.__setitem__(edit_key(sent["messageId"]), forged.to_wire()))

    [entry] = booted.history(BETA, cell)["entries"]
    assert entry["bodyOmitted"] == "redacted"
    assert entry["message"] == ""
    assert "editedAtMs" not in entry


def test_mismatched_author_edit_overlay_is_ignored_on_group_and_direct_projection(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    beta_id = booted.agent_id("beta")
    alpha_recap = send(booted, group, "authentic group recap", "alpha", key="auth-grp-1", kind="recap", tags=["orig"])
    space = booted.app._conversation_placement.write_space(OWNER)
    spoof = BlockEdit(alpha_recap["messageId"], beta_id, "spoofed body", 9999999999999, ("hijack",))
    update_blocks(booted.fs, space, group, lambda v: v.__setitem__(edit_key(alpha_recap["messageId"]), spoof.to_wire()))

    projected_group = {e["messageId"]: e for e in messages(booted, group)}[alpha_recap["messageId"]]
    assert projected_group["message"] == "authentic group recap"
    assert projected_group["tags"] == ["orig"]
    assert "editedAtMs" not in projected_group
    reply = send(booted, group, "answer", key="auth-grp-2", replyTo=alpha_recap["messageId"])
    quoted = next(e for e in messages(booted, group) if e["messageId"] == reply["messageId"])
    assert quoted["replyTo"]["excerpt"] == "authentic group recap"

    direct = record_daemon(golden_daemon, monkeypatch)
    sent = direct.app.handle("message.send", {
        **caller(ALPHA), "to": [BETA], "summary": "direct orig", "message": "authentic direct recap",
        "kind": "recap", "tags": ["orig"], "conversationId": "auth-direct", "idempotencyKey": "auth-dir-1",
    })
    cell = cell_of(ALPHA, BETA, "auth-direct")
    direct.settle()
    direct.forget(sent["messageId"])
    dspace = direct.app._conversation_placement.write_space(OWNER)
    dbeta_id = direct.app.agents.require("beta").agent_id
    dspoof = BlockEdit(sent["messageId"], dbeta_id, "spoofed direct", 9999999999999, ("hijack",))
    update_blocks(direct.fs, dspace, cell, lambda v: v.__setitem__(edit_key(sent["messageId"]), dspoof.to_wire()))

    [projected_direct] = direct.history(BETA, cell)["entries"]
    assert projected_direct["message"] == "authentic direct recap"
    assert projected_direct["tags"] == ["orig"]
    assert "editedAtMs" not in projected_direct


def test_read_overlays_propagates_pending_as_unavailable_never_silent_none(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)

    def pending_read(*_args: Any, **_kwargs: Any) -> Any:
        raise StorageError(ORGFS_CONTENT_PENDING, {"reason": "syncing"})

    monkeypatch.setattr(booted.fs, "read_text", pending_read)
    with pytest.raises(DaemonRequestError) as raised_all:
        read_block_edits(booted.app, conversation_id=group)
    assert raised_all.value.code == ipc_errors.DAEMON_UNAVAILABLE

    with pytest.raises(DaemonRequestError) as raised_one:
        read_block_edit(booted.app, conversation_id=group, block_id="any-block")
    assert raised_one.value.code == ipc_errors.DAEMON_UNAVAILABLE


def test_direct_nonmember_owner_cannot_manage_or_read_agent_agent_direct_chat(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = record_daemon(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    sent = booted.app.handle("message.send", {
        **caller(ALPHA), "to": [BETA], "summary": "agent chat", "message": "private agent recap",
        "kind": "recap", "tags": ["priv"], "conversationId": "agent-only", "idempotencyKey": "priv-1",
    })
    agent_cell = cell_of(ALPHA, BETA, "agent-only")
    booted.settle()
    alpha_id = booted.app.agents.require("alpha").agent_id

    for method, params in (
        ("conversations.members.publish.set", {"conversationId": agent_cell, "memberId": alpha_id, "canPublish": True}),
        ("conversations.block.edit", {"conversationId": agent_cell, "blockId": sent["messageId"], "message": "nope"}),
        ("feed.blocks.publish", {"conversationId": agent_cell, "blockId": sent["messageId"], "published": True}),
    ):
        with pytest.raises(DaemonRequestError) as denied:
            _invoke(booted.app, method, {"from": OWNER, **params})
        assert denied.value.code == ipc_errors.CONVERSATION_NOT_MEMBER

    owner_msg = booted.app.handle("message.send", {
        "from": BOUND_TARGET, "to": [ALPHA], "summary": "owner recap", "message": "owner direct recap",
        "kind": "recap", "tags": ["shared"], "conversationId": "owner-agent", "idempotencyKey": "oa-1",
    })
    owner_cell = cell_of(BOUND_TARGET, ALPHA, "owner-agent")
    booted.settle()

    granted = _invoke(booted.app, "conversations.members.publish.set", {
        "from": BOUND_TARGET, "conversationId": owner_cell, "memberId": alpha_id, "canPublish": True,
    })
    assert granted == {"conversationId": owner_cell, "memberId": alpha_id, "canPublish": True}
    with pytest.raises(DaemonRequestError) as non_owner:
        _invoke(booted.app, "conversations.members.publish.set", {
            **caller(ALPHA), "conversationId": owner_cell, "memberId": alpha_id, "canPublish": False,
        })
    assert non_owner.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    with pytest.raises(DaemonRequestError) as stranger:
        _invoke(booted.app, "conversations.members.publish.set", {
            **caller(GAMMA), "conversationId": owner_cell, "memberId": alpha_id, "canPublish": False,
        })
    assert stranger.value.code == ipc_errors.CONVERSATION_NOT_MEMBER
    pub = _invoke(booted.app, "feed.blocks.publish", {
        "from": BOUND_TARGET, "conversationId": owner_cell, "blockId": owner_msg["messageId"], "published": True,
    })
    assert pub["published"] is True and pub["publishedBy"]["id"] == OWNER
