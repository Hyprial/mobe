"""Declarations for group sends and group history (slice GC3).

``message.send`` declares the two group refusals and takes ``mentions`` over
IPC only: its HTTP profile is unchanged (one agent in ``to``, no
``replyTo``), because the HTTP constraint projection cannot express "``to``
or a group id" (``project_http_params_schema`` takes ``type``,
``properties`` and ``required`` only).  ``conversations.history`` takes a
``c.`` or a ``g.`` id and declares the group refusals.
"""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator

from mobe.core.edge.api.request_catalog.conversations import (
    CONVERSATIONS_HISTORY_SPEC,
    CONVERSATIONS_LIST_SPEC,
)
from mobe.core.edge.api.request_catalog.conversations.groups import CONVERSATIONS_POST_SPEC
from mobe.core.edge.api.request_catalog.conversations.examples import CONVERSATION_EXAMPLES
from mobe.core.edge.api.request_catalog.conversations.group_examples import GROUP_ID
from mobe.core.edge.api.request_catalog.message.send.specs import MESSAGE_SEND_SPEC
from mobe.kernel import example_to_json, project_http_params_schema, validate_method_example_set

GROUP = "g.groupexampleaaaaaaaaaaaaaa"
CELL = "c.aaaaaaaaaaaaaaaaaaaaaaaaaa"
GROUP_CODES = {"CONVERSATION_NOT_FOUND", "CONVERSATION_NOT_MEMBER"}


def _codes(spec) -> set[str]:  # type: ignore[no-untyped-def]
    return {error.code for error in spec.errors}


def test_send_declares_the_group_refusals() -> None:
    assert GROUP_CODES <= _codes(MESSAGE_SEND_SPEC)
    assert "DAEMON_UNAVAILABLE" in _codes(MESSAGE_SEND_SPEC)


def test_history_declares_the_group_refusals_and_list_does_not() -> None:
    assert GROUP_CODES | {"DAEMON_UNAVAILABLE"} <= _codes(CONVERSATIONS_HISTORY_SPEC)
    assert not (GROUP_CODES | {"DAEMON_UNAVAILABLE"}) & _codes(CONVERSATIONS_LIST_SPEC)


def test_send_takes_mentions_over_ipc_and_keeps_its_http_profile() -> None:
    properties = MESSAGE_SEND_SPEC.params_schema["properties"]
    http = project_http_params_schema(
        MESSAGE_SEND_SPEC.params_schema, MESSAGE_SEND_SPEC.http_binding.params_constraints
    )

    assert "mentions" in properties
    assert properties["mentions"]["x-mobe-http-forbidden"] is True
    assert "mentions" not in http["properties"] and "replyTo" not in http["properties"]
    assert "to" in http["required"]


def test_history_takes_a_cell_or_a_group_id() -> None:
    validator = Draft202012Validator(CONVERSATIONS_HISTORY_SPEC.params_schema)

    assert validator.is_valid({"conversationId": CELL})
    assert validator.is_valid({"conversationId": GROUP})
    assert not validator.is_valid({"conversationId": "g.short"})
    assert not validator.is_valid({"conversationId": "dc.aaaaaaaaaaaaaaaaaaaaaaaaaa"})


def test_the_history_examples_show_a_group_page_and_an_unknown_group() -> None:
    [history] = [item for item in CONVERSATION_EXAMPLES if item.method == "conversations.history"]

    validate_method_example_set(CONVERSATIONS_HISTORY_SPEC, history)
    group_page = next(case for case in history.cases if case.name == "group-page")
    unknown = next(case for case in history.cases if case.name == "unknown-group")
    assert group_page.params["conversationId"] == GROUP_ID
    assert [entry["messageClass"] for entry in group_page.result["entries"]][-2:] == [
        "interaction", "interaction",
    ]
    assert group_page.result["entries"][-1]["replyTo"]["from"] == "user:alice"
    assert unknown.error.code == "CONVERSATION_NOT_FOUND"


def _typed_group_page() -> dict[str, Any]:
    history = next(item for item in CONVERSATION_EXAMPLES if item.method == "conversations.history")
    case = next(case for case in history.cases if case.name == "group-page-with-recap")
    return example_to_json(case)["result"]


def test_history_examples_include_a_recap_block_case() -> None:
    entries = _typed_group_page()["entries"]
    published, draft = [entry for entry in entries if entry["kind"] == "recap"]
    assert published["published"] is True and draft["published"] is False
    for block in (published, draft):
        assert block["messageClass"] == "interaction"
        assert block["messageId"] == block["blockId"]
        assert block["author"] == block["from"]
    assert isinstance(published["publishedAtMs"], int)
    assert isinstance(published["publishedBy"], str)


def test_history_result_schema_supports_typed_recap_and_message_blocks() -> None:
    page = _typed_group_page()
    entries = page["entries"]
    published, draft = [entry for entry in entries if entry["kind"] == "recap"]
    validator = Draft202012Validator(CONVERSATIONS_HISTORY_SPEC.result_schema)
    assert validator.is_valid(page)
    plain = next(row for row in entries if row["kind"] == "message" and row["messageClass"] == "interaction")
    edited = {**plain, "blockId": plain["messageId"], "author": plain["from"], "editedAtMs": 1790000125000}
    assert validator.is_valid({**page, "entries": [edited, published, draft]})
    for invalid in (
        {"kind": "note"}, {"blockId": ""}, {"author": ""}, {"tags": ["#release"]},
        {"tags": ["two words"]}, {"tags": ["x" * 33]}, {"tags": [f"t{i}" for i in range(9)]},
        {"editedAtMs": -1}, {"published": "yes"}, {"publishedBy": ""}, {"publishedAtMs": -1},
        {"unexpected": True},
    ):
        assert not validator.is_valid({**page, "entries": [{**published, **invalid}]}), invalid


def test_post_and_send_accept_optional_recap_kind_and_tags() -> None:
    http_send = project_http_params_schema(
        MESSAGE_SEND_SPEC.params_schema, MESSAGE_SEND_SPEC.http_binding.params_constraints
    )
    for schema, target in (
        (CONVERSATIONS_POST_SPEC.params_schema, {"conversationId": GROUP}),
        (http_send, {"to": ["agent:alice:node:worker"]}),
    ):
        validator = Draft202012Validator(schema)
        body = {**target, "message": "release notes", "summary": "notes", "idempotencyKey": "example-recap-post-0001"}
        assert validator.is_valid(body)
        assert validator.is_valid({**body, "kind": "message"})
        assert not validator.is_valid({**body, "kind": "note"})
        recap = {**body, "kind": "recap"}
        assert validator.is_valid({**recap, "tags": ["release", "tagging"]})
        for tags in (["#release"], ["has space"], [f"t{i}" for i in range(9)]):
            assert not validator.is_valid({**recap, "tags": tags}), tags
