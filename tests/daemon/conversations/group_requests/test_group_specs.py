"""Declarations of the group methods and the ``kinds`` list parameter (slice GC2).

The group methods bind the conversation reads' owner-user selector, so over
HTTP the caller is always the owner and the IPC caller aliases are refused
before dispatch.  Their examples validate against their own declarations.
"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from mobe import __version__
from mobe.core.edge.api.interface import daemon_catalog as local_catalog
from mobe.core.edge.api.request_catalog.conversations import CONVERSATIONS_LIST_SPEC
from mobe.core.edge.api.request_catalog.conversations.examples import CONVERSATION_EXAMPLES
from mobe.core.edge.api.request_catalog.conversations.group_examples import GROUP_EXAMPLES
from mobe.core.edge.api.request_catalog.conversations.groups import GROUP_BINDINGS
from mobe.kernel import validate_method_example_set
from mobe.gui.request.request_http.catalog import build_view
from mobe.gui.request.request_http.config import Budgets, RequestHttpConfig
from mobe.gui.request.request_http.server import RequestHttpServer

HOST_ONLY = frozenset({"from", "actor", "sessionRef", "onBehalfOf"})
CALLER = {
    "INVALID_ARGUMENT", "SENDER_UNRESOLVED", "AGENT_ADDRESS_RETIRED", "SENDER_NOT_AUTHENTICATED",
    "AMBIGUOUS_TARGET", "INVALID_AGENT_NAME", "STALE_SESSION", "SESSION_SUPERSEDED",
}
SPECS = {spec.name: spec for spec, _handler in GROUP_BINDINGS}


def test_group_methods_and_their_errors() -> None:
    declared = {name: {error.code for error in spec.errors} - CALLER for name, spec in SPECS.items()}

    assert declared == {
        "conversations.members.leave": {"CALLER_NOT_AUTHORIZED", "DAEMON_UNAVAILABLE"},
        "conversations.members.leave.cancel": {"CALLER_NOT_AUTHORIZED", "DAEMON_UNAVAILABLE"},
        "conversations.members.leave.status": {"CALLER_NOT_AUTHORIZED", "DAEMON_UNAVAILABLE"},
        "conversations.admission": {
            "CONVERSATION_NOT_FOUND", "CONVERSATION_NOT_MEMBER", "CALLER_NOT_AUTHORIZED",
            "UNSUPPORTED_TARGET", "DAEMON_UNAVAILABLE",
        },
        "conversations.group.create": {
            "CONVERSATION_NOT_FOUND", "CONVERSATION_NOT_MEMBER", "CALLER_NOT_AUTHORIZED", "DAEMON_UNAVAILABLE",
            "SUBMIT_OUTCOME_UNKNOWN",
        },
        "conversations.group.list": {
            "CONVERSATION_NOT_FOUND", "CONVERSATION_NOT_MEMBER", "DAEMON_UNAVAILABLE",
        },
        "conversations.create": {
            "CALLER_NOT_AUTHORIZED", "AGENT_NOT_FOUND", "UNSUPPORTED_TARGET", "DAEMON_UNAVAILABLE",
            "SUBMIT_OUTCOME_UNKNOWN",
        },
        "conversations.get": {
            "CONVERSATION_NOT_FOUND", "CONVERSATION_NOT_MEMBER", "DAEMON_UNAVAILABLE",
        },
        "conversations.members.add": {
            "CONVERSATION_NOT_FOUND", "CONVERSATION_NOT_MEMBER", "CALLER_NOT_AUTHORIZED",
            "AGENT_NOT_FOUND", "UNSUPPORTED_TARGET", "DAEMON_UNAVAILABLE", "SUBMIT_OUTCOME_UNKNOWN",
        },
        "conversations.members.remove": {
            "CONVERSATION_NOT_FOUND", "CONVERSATION_NOT_MEMBER", "CALLER_NOT_AUTHORIZED",
            "DAEMON_UNAVAILABLE", "SUBMIT_OUTCOME_UNKNOWN",
        },
        "conversations.post": {
            "SUMMARY_REQUIRED", "INBOX_CONTENT_INVALID", "CONVERSATION_NOT_FOUND", "CONVERSATION_NOT_MEMBER", "BLOCK_NOT_FOUND",
            "DAEMON_UNAVAILABLE", "SUBMIT_OUTCOME_UNKNOWN",
        },
    }
    for spec in SPECS.values():
        assert CALLER <= {error.code for error in spec.errors}, spec.name


def test_the_group_methods_bind_the_list_selector() -> None:
    for name, spec in SPECS.items():
        assert spec.http_exposed is True, name
        assert spec.http_binding == CONVERSATIONS_LIST_SPEC.http_binding, name
        if name == "conversations.admission" or name.startswith("conversations.members.leave"):
            assert spec.audience == ("local-operator",)
        else:
            assert spec.audience == CONVERSATIONS_LIST_SPEC.audience, name
        assert spec.owner == "daemon.conversations", name
        properties = spec.params_schema["properties"]
        for field in HOST_ONLY:
            assert properties[field]["x-mobe-http-forbidden"] is True, (name, field)
        assert spec.mutates is (name not in (
            "conversations.get", "conversations.group.list", "conversations.members.leave.status",
        )), name


def test_every_group_example_set_validates_against_its_declaration() -> None:
    assert {example_set.method for example_set in GROUP_EXAMPLES} == set(SPECS)
    for example_set in GROUP_EXAMPLES:
        validate_method_example_set(SPECS[example_set.method], example_set)


def test_the_list_examples_keep_their_first_cases_and_add_one_with_groups() -> None:
    [listed] = [item for item in CONVERSATION_EXAMPLES if item.method == "conversations.list"]

    assert [case.name for case in listed.cases] == [
        "one-conversation", "no-conversations", "unknown-parameter", "with-groups",
        "groups-only",
    ]
    with_groups = listed.cases[-2]
    assert list(with_groups.params["kinds"]) == ["direct", "group"]
    kinds = [head["kind"] for head in with_groups.result["conversations"]]
    assert kinds == ["group", "agent", "agent"]


def _server(calls: list[dict[str, Any]]) -> RequestHttpServer:
    config = RequestHttpConfig(
        socket_path=Path("/tmp/daemon.sock"), owner="h01-owner", actor="user:h01-owner",
        allowed_hosts=("127.0.0.1",),
        budgets=Budgets(15.0, 5.0, 262144, 8388608, 8, 5.0),
    )

    def request_once(method: str, params: dict[str, Any], **_kwargs: Any) -> Any:
        calls.append({"method": method, "params": dict(params)})
        if method.startswith("conversations.members.leave"):
            item = dict(conversationId=params["conversationId"], account=params["from"], organization="team",
                        joinId="join", version="v1", phase="member", operationId=None, available=True, needsHelp=False)
            return {"items": [item], "next": None} if method.endswith(".status") else {"item": item}
        if method == "conversations.admission":
            return {"ok": True, "items": []}
        return {"ok": True, "participant": params["from"], "conversations": [],
                "nextCursor": None}

    entries = []
    for entry in local_catalog()["methods"]:
        item = dict(entry)
        item.update(declared=True, reason=None,
                    state="available" if entry["httpExposed"] else "disabled")
        item["callable"] = item["state"] == "available"
        entries.append(item)
    server = RequestHttpServer(config, request_once=request_once)
    view = build_view(
        {"version": __version__, "nodeId": "h01-node", "owner": "h01-owner",
         "epoch": "epoch-1", "phase": "serving"},
        {"schemaVersion": 1, "catalogVersion": "1", "epoch": "epoch-1",
         "packageVersion": __version__, "methods": entries},
        socket_path="/tmp/daemon.sock", local_entries=local_catalog()["methods"],
    )
    server._view = replace(view, routes=dict(view.routes))
    server._startup_declaration = view.declaration_digest
    server._startup_http = view.http_contract_digest
    server.refresh = lambda *, force, binding: (server.current_view(), view.backend.phase)
    return server


def test_http_list_with_kinds_injects_the_owner_and_refuses_a_browser_caller() -> None:
    calls: list[dict[str, Any]] = []
    server = _server(calls)

    served = server._invoke("conversations.list", "http-kinds", time.monotonic(),
                            {"kinds": ["direct", "group"]}, None)
    refused = server._invoke("conversations.list", "http-forged", time.monotonic(),
                             {"kinds": ["group"], "from": "agent:h01-owner:n:a.aaaaaaaaaaaaaaaaaaaaaaaaaa"},
                             None)

    assert served.status == 200, served.payload
    assert calls[0] == {"method": "conversations.list",
                        "params": {"kinds": ["direct", "group"], "from": "user:h01-owner"}}
    assert refused.status == 400
    assert refused.payload["dispatch"] == "not-dispatched"
    assert len(calls) == 1


def test_http_admission_binds_the_owner_and_rejects_caller_overrides() -> None:
    calls: list[dict[str, Any]] = []
    server = _server(calls)
    method = "conversations.admission"
    params = {"conversationId": "g." + "a" * 26, "action": "list"}
    served = server._invoke(method, "http-admission", time.monotonic(), params, None)
    assert served.status == 200, served.payload
    for key in HOST_ONLY:
        forged = {**params, key: "agent:h01-owner:n:a.aaaaaaaaaaaaaaaaaaaaaaaaaa"}
        refused = server._invoke(method, "http-forged", time.monotonic(), forged, None)
        assert refused.status == 400, key
        assert refused.payload["dispatch"] == "not-dispatched"
    assert calls == [{"method": method, "params": {**params, "from": "user:h01-owner"}}]


def test_only_host_selects_who_leaves_and_unknown_targets_are_rejected_before_dispatch() -> None:
    calls: list[dict[str, Any]] = []
    server = _server(calls)
    for suffix in ("", ".cancel", ".status"):
        name = "conversations.members.leave" + suffix
        params = {"conversationId": "g." + "b" * 26}
        if suffix != ".status":
            params.update(joinId="join", version="v1")
        for key in (*HOST_ONLY, "memberId", "owner", "uid", "target"):
            refused = server._invoke(name, "forged", time.monotonic(), {**params, key: "user:stranger"}, None)
            assert refused.status == 400 and refused.payload["dispatch"] == "not-dispatched"
        assert calls == []
        served = server._invoke(name, "from-gui", time.monotonic(), params, None)
        assert served.status == 200, served.payload
        assert calls.pop() == {"method": name, "params": {**params, "from": "user:h01-owner"}}
