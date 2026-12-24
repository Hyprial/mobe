"""The shared rules of a call made as the local user, without any transport."""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import mobe.kernel.impl.contracts.daemon.page_access as package
from mobe.kernel import PageAccessError, PageMethod, canonical_user_uri, daemon_request_declarations
from mobe.kernel.impl.contracts.daemon.page_access.phase import bootstrap_state, serving_state

OWNER = "owner@example.test"
USER = canonical_user_uri(OWNER)
AGENT = "agent:owner:node:worker"
TEXT = {"type": "string"}


def _method(**binding: Any) -> PageMethod:
    return PageMethod(
        name="note.write", state="available", callable=True, reason=None,
        binding={"identity": {"mode": "local-owner-user-selector", "param": "actor"}, **binding},
        mode="unary", mutates=True, retry="never", confirmation="none", audience=("local-operator",),
        params_schema={
            "type": "object", "additionalProperties": False, "required": ["text"],
            "properties": {"text": TEXT, "actor": TEXT},
        },
        result_schema={"type": "object"}, errors=(),
    )


def _refused(method: PageMethod, params: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    with pytest.raises(PageAccessError) as caught:
        method.bind_params(params, owner=OWNER, actor=AGENT)
    return caught.value.kind, caught.value.fields


def test_the_user_is_filled_in_and_never_taken_from_the_caller() -> None:
    method, sent = _method(), {"text": "hi"}
    assert method.bind_params(sent, owner=OWNER, actor=AGENT) == {"text": "hi", "actor": USER}
    assert sent == {"text": "hi"}
    for claimed in (USER, "user:someone-else"):
        assert _refused(method, {"text": "hi", "actor": claimed}) == ("selector", ("actor",))
    assert _refused(method, {"text": 1}) == ("schema", ("text",))


def test_a_host_only_field_is_refused_from_the_caller_and_added_after_the_schema() -> None:
    method = replace(
        _method(onBehalfOf="onBehalfOf"), host_only=frozenset({"actor", "onBehalfOf"}),
        params_schema={"type": "object", "additionalProperties": False, "properties": {"text": TEXT}},
    )
    assert method.bind_params({"text": "hi"}, owner=OWNER, actor=AGENT) == {
        "text": "hi", "actor": USER, "onBehalfOf": AGENT,
    }
    assert _refused(method, {"onBehalfOf": AGENT, "actor": USER}) == ("host-only", ("actor", "onBehalfOf"))


@pytest.mark.parametrize("owner", [None, ""])
def test_a_call_that_needs_the_user_is_refused_without_one(owner: str | None) -> None:
    with pytest.raises(PageAccessError) as caught:
        _method().bind_params({"text": "hi"}, owner=owner, actor=AGENT)
    assert (caught.value.kind, caught.value.fields) == ("identity", ("actor",))


@pytest.mark.parametrize("actor", [None, ""])
def test_a_call_that_records_the_acting_agent_is_refused_without_one(actor: str | None) -> None:
    with pytest.raises(PageAccessError) as caught:
        _method(onBehalfOf="onBehalfOf").bind_params({"text": "hi"}, owner=OWNER, actor=actor)
    assert (caught.value.kind, caught.value.fields) == ("identity", ("onBehalfOf",))


def test_a_stream_without_a_user_takes_no_parameter() -> None:
    entry = next(item for item in daemon_request_declarations() if item["name"] == "daemon.subscribe")
    stream = PageMethod.from_catalog([{**entry, "state": "available", "callable": True, "reason": None}])[0]["daemon.subscribe"]
    assert stream.bind_params({}, owner=None, actor=None) == {}
    with pytest.raises(PageAccessError) as caught:
        stream.bind_params({"agents": True}, owner=None, actor=None)
    assert (caught.value.kind, caught.value.fields) == ("identity", ("agents",))
    assert stream.bind_params({"agents": True}, owner=OWNER, actor=AGENT)["agents"] is True


def test_a_declared_deadline_replaces_the_default() -> None:
    assert _method().deadline(15) == 15
    assert replace(_method(), timeout_seconds=60).deadline(15) == 60


def test_the_methods_do_not_depend_on_the_account_state() -> None:
    entries = [{**entry, "state": "available" if entry["httpExposed"] else "disabled",
                "callable": entry["httpExposed"], "reason": None} for entry in daemon_request_declarations()]
    names = set(PageMethod.from_catalog(entries)[0])
    assert len(names) > 100
    for states in (
        [serving_state(entry, has_owner=True) for entry in entries],
        [serving_state(entry, has_owner=False) for entry in entries],
        [bootstrap_state({**entry, "callable": False}) for entry in entries],
    ):
        shown = [{**entry, "state": state, "callable": usable, "reason": reason}
                 for entry, (state, usable, reason) in zip(entries, states, strict=True)]
        assert set(PageMethod.from_catalog(shown)[0]) == names


def test_the_rules_import_nothing_from_a_transport_or_an_outer_layer() -> None:
    for source in Path(package.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            modules = [node.module or ""] if isinstance(node, ast.ImportFrom) else (
                [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
            for module in modules:
                assert not module.startswith(("http.", "fastapi", "starlette", "httpx", "mobe.gui", "mobe.core")), source
