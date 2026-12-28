"""TDD tests for lightweight FeedIndex hygiene, cross-principal ACL, and org scoping."""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from typing import Any

import pytest

from mobe.core.domain.messaging.interface import update_blocks
from mobe.kernel import ipc_errors
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER,
    group_daemon,
    handle,
    make_group,
    refused,
    send,
)
from tests.support.golden.app import golden_daemon as golden_daemon


def _collect_strings(obj: Any, seen: set[int] | None = None) -> list[str]:
    if seen is None:
        seen = set()
    oid = id(obj)
    if oid in seen:
        return []
    seen.add(oid)
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, (int, float, bool, type(None))):
        return []
    out: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.extend(_collect_strings(k, seen))
            out.extend(_collect_strings(v, seen))
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for item in obj:
            out.extend(_collect_strings(item, seen))
    elif is_dataclass(obj):
        for f in fields(obj):
            out.extend(_collect_strings(getattr(obj, f.name), seen))
    elif hasattr(obj, "__dict__"):
        out.extend(_collect_strings(vars(obj), seen))
    return out


def test_feed_index_retains_zero_sensitive_fields_and_eliminates_stale_views(
    golden_daemon, monkeypatch: pytest.MonkeyPatch,
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha", "beta"), title="Confidential Board Sync")
    alpha_id = booted.agent_id("alpha")

    booted.advance(100)
    block_id = send(
        booted, group, "Initial secret recap body", "alpha",
        key="hyg-r1", kind="recap", tags=["confidential-tag"],
    )["messageId"]
    booted.advance(100)
    send(
        booted, group, "Sensitive reply excerpt", "beta",
        key="hyg-rep1", replyTo=block_id, mentions=[OWNER],
    )
    booted.advance(100)
    handle(booted, "feed.blocks.publish", OWNER, conversationId=group, blockId=block_id, published=True)

    listed = handle(booted, "feed.blocks.list", OWNER)
    assert len(listed["items"]) == 1
    handle(booted, "feed.blocks.replies.list", OWNER, conversationId=group, blockId=block_id)
    handle(booted, "feed.blocks.related.list", OWNER)

    entry = booted.app._feed_service.index.get(group)
    assert entry is not None
    for forbidden_attr in ("entries", "published_recaps", "title", "member_names", "member_kinds"):
        assert not hasattr(entry, forbidden_attr), forbidden_attr

    retained_text = "\n".join(_collect_strings(booted.app._feed_service.index))
    for secret in (
        "Initial secret recap body",
        "Sensitive reply excerpt",
        "Confidential Board Sync",
        "confidential-tag",
        "alpha",
        "beta",
    ):
        assert secret not in retained_text, f"FeedIndex retained sensitive value: {secret}"

    booted.advance(200)
    handle(booted, "feed.blocks.publish", OWNER, conversationId=group, blockId=block_id, published=False)
    handle(
        booted, "conversations.block.edit", "alpha",
        conversationId=group, blockId=block_id,
        message="Edited secret recap body", tags=["updated-tag"],
    )
    handle(booted, "feed.blocks.publish", OWNER, conversationId=group, blockId=block_id, published=True)
    fresh = handle(booted, "feed.blocks.get", OWNER, conversationId=group, blockId=block_id)["item"]
    assert fresh["message"] == "Edited secret recap body"
    assert fresh["tags"] == ["updated-tag"]
    assert "Edited secret recap body" not in "\n".join(_collect_strings(booted.app._feed_service.index))
    assert "updated-tag" not in "\n".join(_collect_strings(booted.app._feed_service.index))
    assert fresh["author"]["id"] == alpha_id


def test_cross_principal_acl_and_zero_recap_skip_without_skipping_authority(
    golden_daemon, monkeypatch: pytest.MonkeyPatch,
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    with_recap = make_group(booted, ("alpha", "beta"), key="g-with", title="With Recap")
    chat_only = make_group(booted, ("alpha",), key="g-chat", title="Chat Only")
    beta_id = booted.agent_id("beta")

    booted.advance(100)
    block_id = send(booted, with_recap, "Published item", "alpha", key="cp-r1", kind="recap")["messageId"]
    send(booted, chat_only, "Ordinary chat only", "alpha", key="cp-m1")
    handle(booted, "feed.blocks.publish", OWNER, conversationId=with_recap, blockId=block_id, published=True)

    assert len(handle(booted, "feed.blocks.list", OWNER)["items"]) == 1
    assert handle(booted, "feed.blocks.list", "gamma")["items"] == []
    assert refused(booted, "feed.blocks.get", "gamma", conversationId=with_recap, blockId=block_id).code == ipc_errors.CONVERSATION_NOT_MEMBER

    history_reads: list[str] = []
    real_history = booted.app.read_conversation_history

    def spy_history(method: str, params: dict[str, Any], _trusted_message_origin: str | None = None) -> dict[str, Any]:
        history_reads.append(str(params["conversationId"]))
        return real_history(method, params, _trusted_message_origin=_trusted_message_origin)

    monkeypatch.setattr(booted.app, "read_conversation_history", spy_history)

    assert len(handle(booted, "feed.blocks.list", OWNER)["items"]) == 1
    assert with_recap in history_reads
    assert chat_only not in history_reads

    booted.advance(100)
    new_block = send(booted, chat_only, "Now a recap", "alpha", key="cp-r2", kind="recap")["messageId"]
    handle(booted, "feed.blocks.publish", OWNER, conversationId=chat_only, blockId=new_block, published=True)
    history_reads.clear()
    listed_both = handle(booted, "feed.blocks.list", OWNER)
    assert len(listed_both["items"]) == 2
    assert chat_only in history_reads

    handle(booted, "conversations.members.remove", OWNER, conversationId=with_recap, memberId=beta_id, idempotencyKey="cp-drop-beta")
    assert handle(booted, "feed.blocks.list", "beta")["items"] == []
    assert refused(booted, "feed.blocks.get", "beta", conversationId=with_recap, blockId=block_id).code == ipc_errors.CONVERSATION_NOT_MEMBER


def test_conversation_org_resolves_joined_org_space_and_keeps_home_conversations_none(
    golden_daemon, monkeypatch: pytest.MonkeyPatch,
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    home_group = make_group(booted, ("alpha",), key="org-home", title="Home Group")
    org_group = make_group(booted, ("alpha",), key="org-scoped", title="Org Group")
    booted.advance(100)
    b1 = send(booted, home_group, "Home recap", "alpha", key="org-r1", kind="recap")["messageId"]
    b2 = send(booted, org_group, "Org recap", "alpha", key="org-r2", kind="recap")["messageId"]
    handle(booted, "feed.blocks.publish", OWNER, conversationId=home_group, blockId=b1, published=True)
    handle(booted, "feed.blocks.publish", OWNER, conversationId=org_group, blockId=b2, published=True)

    org_space = booted.fs.create_space("group-acme-eng").space_id
    update_blocks(booted.fs, org_space, org_group, lambda m: m.__setitem__("marker", "1"))

    org_listed = handle(booted, "feed.blocks.list", OWNER, org="group-acme-eng")
    assert [(i["conversationId"], i["org"]) for i in org_listed["items"]] == [(org_group, "group-acme-eng")]
    home_item = handle(booted, "feed.blocks.get", OWNER, conversationId=home_group, blockId=b1)["item"]
    assert home_item["org"] is None
    assert refused(booted, "feed.blocks.list", OWNER, org="unjoined-org").code == ipc_errors.ORG_SPACE_NOT_JOINED
