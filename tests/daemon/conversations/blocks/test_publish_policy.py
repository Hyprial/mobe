"""Publish whitelist and feed.blocks.publish / unpublish policy on blocks (Slice 3).

Pins ``MEMBER.canPublish`` (default owner-only), owner-managed
``conversations.members.publish.set`` (reset on remove + re-add, revoking does
not unpublish), ``feed.blocks.publish`` publish/unpublish rules for both humans
and agents on group and direct conversations (removed members cannot publish or
unpublish), independent CRDT merge of edit and publish keys, and live catalog /
HTTP route activation while retiring the post-based publish operation.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from mobe import __version__
from mobe.core.app.application.messaging.inbox_surface.blocks import publish as publish_module
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _ContentDocument
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.daemon.catalog import daemon_catalog_handler
from mobe.core.edge.api.request_catalog.daemon.declared import NOT_IMPLEMENTED_ERROR, declared_only_names
from mobe.core.edge.api.interface import daemon_catalog as local_catalog
from mobe.gui.request.request_http.catalog import build_view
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
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.support.application_port.daemon import FakeDaemonPort
from tests.support.golden.app import ALPHA, BETA, GAMMA, golden_daemon as golden_daemon


def _invoke(app: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
    return METHOD_REGISTRY.invoke(app, method, params)


def _ident(booted: Any, who: str) -> dict[str, str]:
    if hasattr(booted, "caller"):
        return booted.caller(who)
    return {"from": who} if who in (OWNER, BOUND_TARGET) else caller(who)


def _set_publish(booted: Any, who: str, conv: str, member_id: str, can_publish: bool) -> dict[str, Any]:
    return _invoke(
        booted.app, "conversations.members.publish.set",
        {**_ident(booted, who), "conversationId": conv, "memberId": member_id, "canPublish": can_publish},
    )


def _publish(booted: Any, who: str, conv: str, block_id: str, published: bool) -> dict[str, Any]:
    return _invoke(
        booted.app, "feed.blocks.publish",
        {**_ident(booted, who), "conversationId": conv, "blockId": block_id, "published": published},
    )


def _publish_with_params(
    booted: Any, who: str, conv: str, block_id: str, published: bool, **params: Any
) -> dict[str, Any]:
    return _invoke(
        booted.app,
        "feed.blocks.publish",
        {
            **_ident(booted, who),
            "conversationId": conv,
            "blockId": block_id,
            "published": published,
            **params,
        },
    )


def _members_by_id(booted: Any, group: str) -> dict[str, dict[str, Any]]:
    got = _invoke(booted.app, "conversations.get", {**booted.caller(OWNER), "conversationId": group})
    return {m["memberId"]: m for m in got["members"]}


def test_group_publish_whitelist_default_toggle_and_remove_readd_reset(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    alpha_id, beta_id = booted.agent_id("alpha"), booted.agent_id("beta")

    initial = _members_by_id(booted, group)
    assert initial[OWNER]["canPublish"] is True
    assert initial[alpha_id]["canPublish"] is False
    assert initial[beta_id]["canPublish"] is False

    assert refused(
        booted, "conversations.members.publish.set", "alpha",
        conversationId=group, memberId=alpha_id, canPublish=True,
    ).code == ipc_errors.CALLER_NOT_AUTHORIZED

    granted = _set_publish(booted, OWNER, group, alpha_id, True)
    assert granted == {"conversationId": group, "memberId": alpha_id, "canPublish": True}
    assert _members_by_id(booted, group)[alpha_id]["canPublish"] is True

    alpha_recap = send(booted, group, "alpha draft", "alpha", key="remove-check-1", kind="recap", tags=["eng"])
    _invoke(booted.app, "conversations.members.remove", {
        **booted.caller(OWNER), "conversationId": group, "memberId": alpha_id, "idempotencyKey": "remove-alpha-1",
    })
    assert refused(
        booted, "feed.blocks.publish", "alpha",
        conversationId=group, blockId=alpha_recap["messageId"], published=True,
    ).code == ipc_errors.CONVERSATION_NOT_MEMBER
    _invoke(booted.app, "conversations.members.add", {
        **booted.caller(OWNER), "conversationId": group, "member": "alpha", "idempotencyKey": "readd-alpha-1",
    })
    assert _members_by_id(booted, group)[alpha_id]["canPublish"] is False
    assert refused(
        booted, "feed.blocks.publish", "alpha",
        conversationId=group, blockId=alpha_recap["messageId"], published=True,
    ).code == ipc_errors.CALLER_NOT_AUTHORIZED


def test_group_feed_publish_and_unpublish_policy_for_human_and_agents(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    alpha_id = booted.agent_id("alpha")

    plain = send(booted, group, "plain chat", OWNER, key="plain-1")
    alpha_recap = send(booted, group, "alpha summary", "alpha", key="alpha-recap-1", kind="recap", tags=["eng"])
    beta_recap = send(booted, group, "beta summary", "beta", key="beta-recap-1", kind="recap", tags=["qa"])

    assert refused(booted, "feed.blocks.publish", OWNER, conversationId=group, blockId=plain["messageId"], published=True).code == ipc_errors.BLOCK_NOT_PUBLISHABLE
    assert refused(booted, "feed.blocks.publish", "alpha", conversationId=group, blockId=alpha_recap["messageId"], published=True).code == ipc_errors.CALLER_NOT_AUTHORIZED

    _set_publish(booted, OWNER, group, alpha_id, True)
    assert refused(booted, "feed.blocks.publish", "alpha", conversationId=group, blockId=beta_recap["messageId"], published=True).code == ipc_errors.CALLER_NOT_AUTHORIZED

    pub_alpha = _publish(booted, "alpha", group, alpha_recap["messageId"], True)
    assert pub_alpha["published"] is True and pub_alpha["publishedBy"]["id"] == alpha_id
    assert pub_alpha["publishedBy"]["kind"] == "agent" and isinstance(pub_alpha["publishedAtMs"], int)
    assert _publish(booted, "alpha", group, alpha_recap["messageId"], True) == pub_alpha

    pub_beta = _publish(booted, OWNER, group, beta_recap["messageId"], True)
    assert pub_beta["published"] is True and pub_beta["publishedBy"]["id"] == OWNER and pub_beta["publishedBy"]["kind"] == "user"

    _set_publish(booted, OWNER, group, alpha_id, False)
    by_id = {e["messageId"]: e for e in messages(booted, group)}
    assert by_id[alpha_recap["messageId"]]["published"] is True
    assert by_id[alpha_recap["messageId"]]["publishedBy"] == alpha_id
    assert by_id[alpha_recap["messageId"]]["publishedAtMs"] == pub_alpha["publishedAtMs"]

    for changes in (
        {"message": "alpha updated summary"},
        {"tags": ["release"]},
        {"message": "other", "tags": []},
    ):
        error = refused(
            booted, "conversations.block.edit", "alpha",
            conversationId=group, blockId=alpha_recap["messageId"], **changes,
        )
        assert error.code == ipc_errors.CALLER_NOT_AUTHORIZED
    after_edit = {e["messageId"]: e for e in messages(booted, group)}[alpha_recap["messageId"]]
    assert after_edit == by_id[alpha_recap["messageId"]]

    assert refused(booted, "feed.blocks.publish", "beta", conversationId=group, blockId=alpha_recap["messageId"], published=False).code == ipc_errors.CALLER_NOT_AUTHORIZED

    unpub = _publish(booted, "alpha", group, alpha_recap["messageId"], False)
    assert unpub["conversationId"] == group and unpub["blockId"] == alpha_recap["messageId"]
    assert unpub["published"] is False and unpub["publishedBy"] is None and unpub["publishedAtMs"] is None
    assert isinstance(unpub["publishedVersionMs"], int)
    after_unpub = {e["messageId"]: e for e in messages(booted, group)}[alpha_recap["messageId"]]
    assert after_unpub["published"] is False and "publishedBy" not in after_unpub and "publishedAtMs" not in after_unpub
    assert after_unpub["message"] == "alpha summary" and after_unpub["tags"] == ["eng"]

    assert _publish(booted, "beta", group, beta_recap["messageId"], False)["published"] is False


def test_publish_operation_receipt_can_be_confirmed_and_reports_structured_conflicts(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    recap = send(booted, group, "operation body", OWNER, key="operation-receipt", kind="recap", tags=["eng"])
    block_id = recap["messageId"]
    operation_key = "publication-operation-receipt-1"

    published = _publish_with_params(
        booted,
        OWNER,
        group,
        block_id,
        True,
        publicationOperationKey=operation_key,
        expectedMessage="operation body",
        expectedTags=["eng"],
        expectedEditedAtMs=None,
        expectedPublishedVersionMs=None,
    )
    assert published["published"] is True
    assert published["operationConfirmed"] is False

    confirmed = _publish_with_params(
        booted,
        OWNER,
        group,
        block_id,
        True,
        publicationOperationKey=operation_key,
        confirmOnly=True,
    )
    assert confirmed == {**published, "operationConfirmed": True}

    _publish(booted, OWNER, group, block_id, False)
    after_unpublish = _publish_with_params(
        booted, OWNER, group, block_id, True,
        publicationOperationKey=operation_key, confirmOnly=True,
    )
    assert after_unpublish["operationConfirmed"] is True
    assert after_unpublish["published"] is False

    _publish(booted, OWNER, group, block_id, True)
    after_republish = _publish_with_params(
        booted, OWNER, group, block_id, True,
        publicationOperationKey=operation_key, confirmOnly=True,
    )
    assert after_republish["operationConfirmed"] is True
    assert after_republish["published"] is True

    writes = 0
    original_write = booted.fs.write_text

    def count_writes(*args: Any, **kwargs: Any):
        nonlocal writes
        writes += 1
        return original_write(*args, **kwargs)

    monkeypatch.setattr(booted.fs, "write_text", count_writes)
    with pytest.raises(DaemonRequestError) as missing_key:
        _publish_with_params(
            booted, OWNER, group, block_id, True, confirmOnly=True,
        )
    assert missing_key.value.data == {"reason": "publish-operation-unavailable", "field": "operationKey"}
    assert writes == 0

    for field, value in (
        ("message", "changed body"),
        ("tags", ["changed"]),
        ("editedAtMs", 42),
        ("publishedVersionMs", published["publishedVersionMs"] + 1),
    ):
        params = {"publicationOperationKey": operation_key, "confirmOnly": True}
        if field == "message":
            params["expectedMessage"] = value
        elif field == "tags":
            params["expectedTags"] = value
        else:
            params[f"expected{field[0].upper()}{field[1:]}"] = value
        with pytest.raises(DaemonRequestError) as caught:
            _publish_with_params(booted, OWNER, group, block_id, True, **params)
        assert caught.value.code == ipc_errors.INVALID_ARGUMENT
        assert caught.value.data == {"reason": "publish-confirmation-conflict", "field": field}

    with pytest.raises(DaemonRequestError) as missing:
        _publish_with_params(
            booted,
            OWNER,
            group,
            block_id,
            True,
            publicationOperationKey="missing-operation",
            confirmOnly=True,
        )
    assert missing.value.code == ipc_errors.INVALID_ARGUMENT
    assert missing.value.data == {"reason": "publish-operation-unavailable", "field": "operationKey"}


def test_author_edit_rechecks_publication_at_commit(golden_daemon, monkeypatch):
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    root = send(booted, group, "original", key="root", kind="recap")["messageId"]
    ref = {"conversationId": group, "blockId": root}
    edited = _invoke(booted.app, "conversations.block.edit", {
        **booted.caller(OWNER), **ref, "message": "before publication", "tags": ["original"],
    })
    original_write = booted.fs.write_text
    changes = []

    def write(space, path, content, **kwargs):
        if not changes and "late-edit" in content:
            changes.append(path)
            _publish(booted, OWNER, group, root, True)
        return original_write(space, path, content, **kwargs)

    monkeypatch.setattr(booted.fs, "write_text", write)
    error = refused(booted, "conversations.block.edit", OWNER, **ref, message="late-edit", tags=["changed"])
    assert len(changes) == 1
    assert error.code == ipc_errors.CALLER_NOT_AUTHORIZED
    [only] = messages(booted, group)
    assert only["published"] is True
    assert only["message"] == "before publication" and only["tags"] == ["original"]
    assert only["editedAtMs"] == edited["editedAtMs"]


def test_group_publish_rechecks_live_block_kind_before_write(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    recap = send(booted, group, "draft recap", OWNER, key="publish-recheck", kind="recap")
    block_id = recap["messageId"]
    original_fold = publish_module.fold_group_values

    def changed_kind(*args: Any, **kwargs: Any):
        entries, state = original_fold(*args, **kwargs)
        return tuple(replace(entry, kind="message") if entry.entry_id == block_id else entry for entry in entries), state

    monkeypatch.setattr(publish_module, "fold_group_values", changed_kind)
    with pytest.raises(DaemonRequestError) as caught:
        _publish(booted, OWNER, group, block_id, True)
    assert caught.value.code == ipc_errors.BLOCK_NOT_PUBLISHABLE
    entry = next(item for item in messages(booted, group) if item["messageId"] == block_id)
    assert entry["published"] is False


def test_direct_publish_rechecks_live_membership_before_write(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = record_daemon(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    sent = booted.app.handle("message.send", {
        "from": BOUND_TARGET, "to": [ALPHA], "summary": "owner recap", "message": "for owner direct",
        "kind": "recap", "tags": ["owner"], "conversationId": "direct-recheck", "idempotencyKey": "direct-recheck-1",
    })
    cell = cell_of(BOUND_TARGET, ALPHA, "direct-recheck")
    booted.settle()

    original_load = publish_module.load_direct
    monkeypatch.setattr(publish_module, "load_direct", lambda app, conversation_id, caller_subject: (
        frozenset(), *original_load(app, conversation_id, caller_subject)[1:]
    ))
    with pytest.raises(DaemonRequestError) as caught:
        _publish(booted, BOUND_TARGET, cell, sent["messageId"], True)
    assert caught.value.code == ipc_errors.CONVERSATION_NOT_MEMBER


def _continue(booted, group, source, parent, key):
    return _invoke(booted.app, "conversations.post", {
        **booted.caller(OWNER), "conversationId": group, "message": key, "summary": key,
        "replyTo": parent, "feedBlockId": source, "idempotencyKey": key.ljust(24, "0"),
    })


def test_removed_feed_block_rejects_new_replies_but_keeps_replays_and_chat(golden_daemon, monkeypatch):
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    source = send(booted, group, "source", key="source", kind="recap")["messageId"]
    _publish(booted, OWNER, group, source, True)
    first = _continue(booted, group, source, source, "first")
    nested = _continue(booted, group, source, first["messageId"], "nested")
    _publish(booted, OWNER, group, source, False)
    before = messages(booted, group)
    for parent in (source, nested["messageId"]):
        with pytest.raises(DaemonRequestError) as caught:
            _continue(booted, group, source, parent, "stale")
        assert caught.value.code == ipc_errors.BLOCK_NOT_FOUND
    repeated = _continue(booted, group, source, source, "first")
    assert repeated["messageId"] == first["messageId"]
    assert repeated["deliveries"][0]["duplicate"] is True
    assert messages(booted, group) == before
    direct_reply = send(booted, group, "ordinary group reply", key="chat", replyTo=source)
    assert messages(booted, group)[-1]["messageId"] == direct_reply["messageId"]


def test_feed_reply_must_descend_from_the_selected_published_recap(golden_daemon, monkeypatch):
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    root = send(booted, group, "first", key="root", kind="recap")["messageId"]
    other = send(booted, group, "other", key="other", kind="recap")["messageId"]
    _publish(booted, OWNER, group, root, True)
    _publish(booted, OWNER, group, other, True)
    child = _continue(booted, group, other, other, "child")
    for fields in ({}, {"replyTo": root, "kind": "recap"}):
        with pytest.raises(DaemonRequestError) as caught:
            _invoke(booted.app, "conversations.post", {
                **booted.caller(OWNER), "conversationId": group, "message": "invalid", "summary": "invalid",
                "feedBlockId": root, "idempotencyKey": "invalid-feed-continuation", **fields,
            })
        assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    before = messages(booted, group)
    for parent in (other, child["messageId"]):
        with pytest.raises(DaemonRequestError) as caught:
            _continue(booted, group, root, parent, "unrelated")
        assert caught.value.code == ipc_errors.BLOCK_NOT_FOUND
    assert messages(booted, group) == before


def test_feed_reply_rechecks_publication_after_a_concurrent_document_write(golden_daemon, monkeypatch):
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    root = send(booted, group, "root", key="root", kind="recap")["messageId"]
    _publish(booted, OWNER, group, root, True)
    original_write = booted.fs.write_text
    changes = []

    def write(space, path, content, **kwargs):
        if not changes and "race-post" in content:
            changes.append(path)
            _publish(booted, OWNER, group, root, False)
        return original_write(space, path, content, **kwargs)

    monkeypatch.setattr(booted.fs, "write_text", write)
    with pytest.raises(DaemonRequestError) as caught:
        _continue(booted, group, root, root, "race-post")
    assert len(changes) == 1
    assert caught.value.code == ipc_errors.BLOCK_NOT_FOUND
    [only] = messages(booted, group)
    assert only["messageId"] == root
    assert only["published"] is False


def test_direct_publish_whitelist_and_feed_publish(
    golden_daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = record_daemon(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    owner_chat = booted.app.handle("message.send", {
        "from": BOUND_TARGET, "to": [ALPHA], "summary": "owner recap", "message": "for owner direct",
        "kind": "recap", "tags": ["owner"], "conversationId": "direct-recap", "idempotencyKey": "direct-owner-1",
    })
    alpha_sent = booted.app.handle("message.send", {
        **caller(ALPHA), "to": [BOUND_TARGET], "summary": "direct recap", "message": "direct recap body",
        "kind": "recap", "tags": ["sync"], "conversationId": "direct-recap", "idempotencyKey": "direct-pub-1",
    })
    cell = cell_of(BOUND_TARGET, ALPHA, "direct-recap")
    booted.settle()
    alpha_id = booted.app.agents.require("alpha").agent_id

    with pytest.raises(DaemonRequestError) as denied:
        _publish(booted, ALPHA, cell, alpha_sent["messageId"], True)
    assert denied.value.code == ipc_errors.CALLER_NOT_AUTHORIZED

    with pytest.raises(DaemonRequestError) as non_owner_set:
        _set_publish(booted, ALPHA, cell, alpha_id, True)
    assert non_owner_set.value.code == ipc_errors.CALLER_NOT_AUTHORIZED

    with pytest.raises(DaemonRequestError) as outsider_set:
        _set_publish(booted, GAMMA, cell, alpha_id, True)
    assert outsider_set.value.code == ipc_errors.CONVERSATION_NOT_MEMBER

    _set_publish(booted, BOUND_TARGET, cell, alpha_id, True)
    published = _publish(booted, ALPHA, cell, alpha_sent["messageId"], True)
    assert published["published"] is True and published["publishedBy"]["id"] == alpha_id
    with pytest.raises(DaemonRequestError) as denied_edit:
        _invoke(booted.app, "conversations.block.edit", {
            **_ident(booted, ALPHA), "conversationId": cell, "blockId": alpha_sent["messageId"],
            "message": "replace published",
        })
    assert denied_edit.value.code == ipc_errors.CALLER_NOT_AUTHORIZED

    owner_pub = _publish(booted, BOUND_TARGET, cell, owner_chat["messageId"], True)
    assert owner_pub["published"] is True and owner_pub["publishedBy"]["id"] == OWNER
    _set_publish(booted, BOUND_TARGET, cell, OWNER, False)
    assert _publish(booted, BOUND_TARGET, cell, owner_chat["messageId"], False)["published"] is False
    with pytest.raises(DaemonRequestError) as revoked_owner:
        _publish(booted, BOUND_TARGET, cell, owner_chat["messageId"], True)
    assert revoked_owner.value.code == ipc_errors.CALLER_NOT_AUTHORIZED

    by_id = {e["messageId"]: e for e in booted.history(BOUND_TARGET, cell)["entries"]}
    assert by_id[alpha_sent["messageId"]]["published"] is True
    assert by_id[alpha_sent["messageId"]]["publishedBy"] == alpha_id
    assert by_id[alpha_sent["messageId"]]["publishedAtMs"] == published["publishedAtMs"]

    with pytest.raises(DaemonRequestError) as outsider:
        _publish(booted, GAMMA, cell, alpha_sent["messageId"], False)
    assert outsider.value.code == ipc_errors.CONVERSATION_NOT_MEMBER

    assert _publish(booted, ALPHA, cell, alpha_sent["messageId"], False)["published"] is False
    by_id_after = {e["messageId"]: e for e in booted.history(BOUND_TARGET, cell)["entries"]}
    assert by_id_after[alpha_sent["messageId"]]["published"] is False
    assert "publishedBy" not in by_id_after[alpha_sent["messageId"]]

    agent_only = booted.app.handle("message.send", {
        **caller(ALPHA), "to": [BETA], "summary": "agent chat", "message": "agent chat body",
        "kind": "recap", "tags": ["priv"], "conversationId": "agent-only", "idempotencyKey": "agent-only-1",
    })
    agent_cell = cell_of(ALPHA, BETA, "agent-only")
    booted.settle()
    with pytest.raises(DaemonRequestError) as nonmember_owner:
        _set_publish(booted, BOUND_TARGET, agent_cell, alpha_id, True)
    assert nonmember_owner.value.code == ipc_errors.CONVERSATION_NOT_MEMBER
    with pytest.raises(DaemonRequestError) as nonmember_pub:
        _publish(booted, BOUND_TARGET, agent_cell, agent_only["messageId"], True)
    assert nonmember_pub.value.code == ipc_errors.CONVERSATION_NOT_MEMBER


def test_concurrent_edit_and_publish_merge_independently_in_crdt() -> None:
    def wire(data: dict[str, str]) -> str:
        return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    base = {"b1": json.dumps({"entryId": "b1", "kind": "recap", "body": "base"})}
    initial = _ContentDocument(client_id=1)
    initial.set(wire(base), blocks=True)
    editor = _ContentDocument(client_id=2, update=initial.export())
    publisher = _ContentDocument(client_id=3, update=initial.export())
    edit_val = json.dumps({"format": "mobe-block-edit/v1", "blockId": "b1", "message": "v2"})
    pub_val = json.dumps({"format": "mobe-block-publish/v1", "blockId": "b1", "published": True})
    editor.set(wire({**base, "edit:b1": edit_val}), blocks=True)
    publisher.set(wire({**base, "publish:b1": pub_val}), blocks=True)
    e_delta, p_delta = editor.export(), publisher.export()
    editor.update(p_delta)
    publisher.update(e_delta)
    assert editor.value() == publisher.value()
    merged = json.loads(editor.value())
    assert merged["b1"] == base["b1"] and merged["edit:b1"] == edit_val and merged["publish:b1"] == pub_val


def test_real_bindings_are_live_in_catalog_and_http_routes() -> None:
    implemented = {"conversations.block.edit", "conversations.members.publish.set", "feed.blocks.publish"}
    assert implemented.isdisjoint(declared_only_names())
    assert METHOD_REGISTRY.get("feed.publish") is None
    for name in implemented:
        assert NOT_IMPLEMENTED_ERROR not in METHOD_REGISTRY.get(name).spec.errors  # type: ignore[union-attr]

    class _App(FakeDaemonPort):
        epoch = "epoch-1"
        inbox_service_ready = True
        restore_done = True

    catalog = daemon_catalog_handler(_App(), {})
    view = build_view(
        {"version": __version__, "nodeId": "node", "owner": "owner", "epoch": "epoch-1", "phase": "serving"},
        catalog, socket_path="/tmp/daemon.sock", local_entries=local_catalog()["methods"],
    )
    assert implemented <= set(view.routes)
    assert "feed.publish" not in view.routes
