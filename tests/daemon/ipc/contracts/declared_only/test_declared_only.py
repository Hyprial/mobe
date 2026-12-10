"""Methods declared ahead of their implementation (GUI rework C).

Decision: a method bound to ``DeclaredOnly`` is in the contract with its
examples, is ``unsupported``/``DECLARED_ONLY`` in ``daemon.catalog`` whatever
the restore state, gets no HTTP route (so ``/ready`` never waits for it), and
refuses an IPC call with the declared not-implemented error.
"""

from __future__ import annotations

import functools
import threading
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
from mobe.core.edge.api.request_http.catalog import build_view
from mobe.daemon import daemon_catalog as local_catalog
from mobe.kernel import DaemonRequestError

RECAP = {
    "conversations.recaps.list",
    "conversations.recap.status",
    "conversations.recap.request",
    "conversations.recap.tags.add",
}
CONVERSATION_SURFACE = {
    "conversations.unread.list",
    "conversations.read.mark",
    "conversations.title.set",
    "conversations.find",
}
FEED = {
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
NOTIFICATIONS = {"notifications.list", "notifications.seen", "notifications.status"}
ACCOUNT = {
    "user.device.list",
    "user.profile.get",
    "user.profile.set",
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
EXPECTED = RECAP | CONVERSATION_SURFACE | FEED | NOTIFICATIONS | ACCOUNT | AVATAR | LIBRARY
PING = {
    "version": __version__,
    "nodeId": "node",
    "owner": "owner",
    "epoch": "epoch-1",
    "phase": "serving",
}


class _App:
    def __init__(self, *, restoring: bool = False) -> None:
        self.epoch = "epoch-1"
        self._inbox = object()
        self._restore_done = threading.Event()
        if not restoring:
            self._restore_done.set()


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
