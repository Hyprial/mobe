"""Methods declared ahead of their implementation (GUI rework C).

Decision: a method bound to ``DeclaredOnly`` is in the contract with its
examples, is ``unsupported``/``DECLARED_ONLY`` in ``daemon.catalog`` whatever
the restore state, gets no HTTP route (so ``/ready`` never waits for it), and
refuses an IPC call with the declared not-implemented error.
"""

from __future__ import annotations

import functools
from typing import Any

import pytest

from mobe import __version__
from mobe.core.edge.api.request_catalog.daemon.catalog import daemon_catalog_handler
from mobe.core.edge.api.request_catalog.daemon.declared import (
    DECLARED_ONLY_REASON,
    NOT_IMPLEMENTED_ERROR,
    declared_only_names,
)
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY, daemon_openapi
from mobe.gui.request.request_http.catalog import build_view
from mobe.core.edge.api.interface import daemon_catalog as local_catalog
from mobe.kernel import DaemonRequestError
from tests.support.application_port.daemon import FakeDaemonPort

RETIRED_RECAP = {
    "conversations.recaps.list",
    "conversations.recap.status",
    "conversations.recap.request",
    "conversations.recap.tags.add",
}
CONVERSATION_BLOCKS = {
    "conversations.block.edit",
    "conversations.members.publish.set",
}
CONVERSATION_SURFACE = {
    "conversations.title.set",
    "conversations.find",
}
RETIRED_FEED = {
    "feed.publish",
    "feed.list",
    "feed.get",
    "feed.like.set",
    "feed.save.set",
    "feed.read",
    "feed.related.list",
    "feed.status",
    "feed.replies.list",
    "feed.ref.resolve",
}
FEED_BLOCKS_LIVE = {
    "feed.blocks.publish",
    "feed.blocks.list",
    "feed.blocks.recover",
    "feed.blocks.get",
    "feed.blocks.like.set",
    "feed.blocks.save.set",
    "feed.blocks.read",
    "feed.blocks.related.list",
    "feed.blocks.status",
    "feed.blocks.replies.list",
    "feed.blocks.ref.resolve",
}
FEED_BLOCKS: set[str] = set()
NOTIFICATIONS = {"notifications.list", "notifications.seen", "notifications.status"}
ACCOUNT = {
    "user.device.list",
    "daemon.restart",
    "autoupdate.history",
}
AVATAR = {
    "avatar.list",
    "avatar.set",
    "avatar.image.upload.begin",
    "avatar.image.upload.append",
    "avatar.image.upload.commit",
    "avatar.image.read",
}
LIBRARY = {"agent.library.list"}
EXPECTED = CONVERSATION_SURFACE | ACCOUNT | AVATAR | LIBRARY
PING = {
    "version": __version__,
    "nodeId": "node",
    "owner": "owner",
    "epoch": "epoch-1",
    "phase": "serving",
}


class _App(FakeDaemonPort):
    def __init__(self, *, restoring: bool = False) -> None:
        self.epoch = "epoch-1"
        self.inbox_service_ready = True
        self.restore_done = not restoring


@functools.lru_cache(maxsize=1)
def _operations() -> dict[str, dict[str, Any]]:
    paths = daemon_openapi()["paths"]
    return {path.rsplit("/", 1)[-1]: item["post"] for path, item in paths.items()}


def _success_params(method: str) -> Any:
    cases = _operations()[method]["x-mobe-examples"]
    return next(case["params"] for case in cases if case["kind"] == "success")


def test_the_declared_only_methods_are_exactly_the_expected_set() -> None:
    assert declared_only_names() == EXPECTED


@pytest.mark.parametrize("restoring", [False, True])
def test_catalog_reports_declared_only_methods_unsupported(restoring: bool) -> None:
    document = daemon_catalog_handler(_App(restoring=restoring), {})
    states = {
        entry["name"]: (entry["state"], entry["callable"], entry["reason"])
        for entry in document["methods"]
        if entry["name"] in EXPECTED
    }
    assert states == {name: ("unsupported", False, DECLARED_ONLY_REASON) for name in EXPECTED}


def test_http_entry_builds_no_route_for_them() -> None:
    catalog = daemon_catalog_handler(_App(), {})
    view = build_view(
        PING, catalog, socket_path="/tmp/daemon.sock", local_entries=local_catalog()["methods"],
    )
    assert EXPECTED.isdisjoint(view.routes)
    assert {name: view.skipped.get(name) for name in EXPECTED} == {
        name: DECLARED_ONLY_REASON for name in EXPECTED
    }
    assert "conversations.history" in view.routes
    assert NOTIFICATIONS.issubset(view.routes)


@pytest.mark.parametrize("method", sorted(EXPECTED))
def test_ipc_call_is_refused_as_not_implemented(method: str) -> None:
    with pytest.raises(DaemonRequestError) as raised:
        METHOD_REGISTRY.invoke(_App(), method, _success_params(method))
    assert raised.value.code == NOT_IMPLEMENTED_ERROR.code
    assert raised.value.data == {"method": method, "reason": DECLARED_ONLY_REASON}


@pytest.mark.parametrize("method", sorted(EXPECTED))
def test_contract_carries_examples_and_the_http_profile(method: str) -> None:
    operation = _operations()[method]
    kinds = {case["kind"] for case in operation["x-mobe-examples"]}
    assert "success" in kinds and "invalid-params" in kinds
    spec = METHOD_REGISTRY.get(method).spec  # type: ignore[union-attr]
    assert spec.http_exposed and "local-operator" in spec.audience
    assert spec.retry == ("never" if spec.mutates else "safe")
    assert NOT_IMPLEMENTED_ERROR in spec.errors
    keyed = "idempotencyKey" in spec.params_schema["properties"]
    assert keyed == (spec.mock_echo is not None)
    if keyed:
        assert {"operationId", "replayed"} <= set(spec.result_schema["properties"])


def test_additive_conversation_block_and_publish_whitelist_contracts() -> None:
    edit_spec = METHOD_REGISTRY.get("conversations.block.edit").spec  # type: ignore[union-attr]
    assert set(edit_spec.params_schema["required"]) == {"conversationId", "blockId"}
    assert {"message", "tags"} <= set(edit_spec.params_schema["properties"])

    whitelist_spec = METHOD_REGISTRY.get("conversations.members.publish.set").spec  # type: ignore[union-attr]
    assert set(whitelist_spec.params_schema["required"]) == {"conversationId", "memberId", "canPublish"}

    get_conv_spec = METHOD_REGISTRY.get("conversations.get").spec  # type: ignore[union-attr]
    member_props = get_conv_spec.result_schema["properties"]["members"]["items"]["properties"]
    assert member_props["canPublish"] == {
        "type": "boolean",
        "description": "Whether this member is on the conversation's publish whitelist.",
    }
    assert "canPublish" not in get_conv_spec.result_schema["properties"]["members"]["items"]["required"]


def test_feed_blocks_contracts_use_block_identity_without_legacy_post_id() -> None:
    import json

    ops = _operations()
    for method in sorted(FEED_BLOCKS | FEED_BLOCKS_LIVE):
        text = json.dumps(ops[method], sort_keys=True)
        assert '"postId"' not in text, method
        assert '"recapId"' not in text, method
        assert '"FEED_POST_' not in text, method

    publish_spec = METHOD_REGISTRY.get("feed.blocks.publish").spec  # type: ignore[union-attr]
    assert set(publish_spec.params_schema["required"]) == {"conversationId", "blockId", "published"}
    assert "idempotencyKey" not in publish_spec.params_schema["properties"]
    assert set(publish_spec.result_schema["required"]) == {
        "conversationId", "blockId", "published", "publishedBy", "publishedAtMs",
    }

    list_spec = METHOD_REGISTRY.get("feed.blocks.list").spec  # type: ignore[union-attr]
    assert set(list_spec.result_schema["required"]) == {"items", "total", "nextCursor"}
    assert list_spec.result_schema["properties"]["partial"] == {"type": "boolean"}
    item = list_spec.result_schema["properties"]["items"]["items"]
    item_props = item["properties"]
    assert set(item_props) == {
        "conversationId", "blockId", "ref", "conversationKind", "conversationTitle",
        "org", "canReply", "author", "message", "tags", "createdAtMs", "editedAtMs",
        "publishedBy", "publishedAtMs", "canUnpublish", "likeCount", "liked", "saved",
        "replyCount", "unread", "remoteOnly", "remoteSource",
    }
    assert set(item_props) - set(item["required"]) == {"remoteOnly", "remoteSource"}
    assert item_props["remoteOnly"] == {"type": "boolean"}
    assert tuple(item_props["remoteSource"]["enum"]) == ("group",)

    get_spec = METHOD_REGISTRY.get("feed.blocks.get").spec  # type: ignore[union-attr]
    assert set(get_spec.params_schema["required"]) == {"conversationId", "blockId"}
    assert set(get_spec.result_schema["required"]) == {"item"}
    assert get_spec.result_schema["properties"]["item"] == item

    read_spec = METHOD_REGISTRY.get("feed.blocks.read").spec  # type: ignore[union-attr]
    assert set(read_spec.params_schema["required"]) == {"items"}
    assert set(read_spec.result_schema["required"]) == {"cleared"}

    status_spec = METHOD_REGISTRY.get("feed.blocks.status").spec  # type: ignore[union-attr]
    assert set(status_spec.result_schema["required"]) == {"relatedUnread", "hasUnreadPosts"}

    resolve_spec = METHOD_REGISTRY.get("feed.blocks.ref.resolve").spec  # type: ignore[union-attr]
    assert set(resolve_spec.result_schema["required"]) == {"conversationId", "blockId", "org"}


def test_retired_recap_and_legacy_feed_methods_are_removed_from_registry_and_openapi() -> None:
    ops = _operations()
    for method in sorted(RETIRED_RECAP | RETIRED_FEED):
        assert METHOD_REGISTRY.get(method) is None, method
        assert method not in ops, method
