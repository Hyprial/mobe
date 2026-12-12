"""Declarations for group sends and group history (slice GC3).

``message.send`` declares the two group refusals and takes ``mentions`` over
IPC only: its HTTP profile is unchanged (one agent in ``to``, no
``replyTo``), because the HTTP constraint projection cannot express "``to``
or a group id" (``project_http_params_schema`` takes ``type``,
``properties`` and ``required`` only).  ``conversations.history`` takes a
``c.`` or a ``g.`` id and declares the group refusals.
"""

from __future__ import annotations

from jsonschema import Draft202012Validator

from mobe.core.edge.api.request_catalog.conversations import (
    CONVERSATIONS_HISTORY_SPEC,
    CONVERSATIONS_LIST_SPEC,
)
from mobe.core.edge.api.request_catalog.conversations.groups import CONVERSATIONS_POST_SPEC
from mobe.core.edge.api.request_catalog.conversations.examples import CONVERSATION_EXAMPLES
from mobe.core.edge.api.request_catalog.conversations.group_examples import GROUP_ID
from mobe.core.edge.api.request_catalog.message.send.specs import MESSAGE_SEND_SPEC
from mobe.kernel import project_http_params_schema, validate_method_example_set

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


def _history_page(entries: list[dict[str, object]]) -> dict[str, object]:
    return {
        "ok": True,
        "conversationId": GROUP,
        "entries": entries,
        "nextCursor": None,
        "legacyConversationId": GROUP,
    }


def _base_entry(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "kind": "message",
        "messageId": "m-1",
        "conversationId": GROUP,
        "from": "user:alice",
        "to": GROUP,
        "intent": "request",
        "createdAtMs": 1790000120000,
        "message": "hello",
        "origin": {},
    }
    entry.update(overrides)
    return entry


def test_history_result_schema_supports_typed_recap_and_message_blocks() -> None:
    validator = Draft202012Validator(CONVERSATIONS_HISTORY_SPEC.result_schema)
    recap_id = "5d0b7c1e-2f4a-5b8c-9d3e-6a1f0b2c4d5e"
    recap_entry = _base_entry(
        kind="recap",
        messageId=recap_id,
        blockId=recap_id,
        author="a.workeraaaaaaaaaaaaaaaaaaaa",
        **{"from": "a.workeraaaaaaaaaaaaaaaaaaaa"},
        message="worker cut the release branch and is tagging it.",
        tags=["release", "tagging"],
        editedAtMs=1790000360000,
        published=True,
        publishedBy="user:alice",
        publishedAtMs=1790000365000,
    )
    ordinary_entry = _base_entry(
        blockId="m-1",
        author="user:alice",
        messageClass="interaction",
        editedAtMs=1790000125000,
    )
    system_entry = _base_entry(
        messageId="sys-1",
        messageClass="system",
        system={"event": "created", "memberId": "user:alice"},
    )

    assert validator.is_valid(_history_page([system_entry, ordinary_entry, recap_entry]))
    assert validator.is_valid(_history_page([_base_entry(kind="recap", messageId="r-1", blockId="r-1", author="user:alice", published=False)]))

    invalid_entries = [
        _base_entry(kind="note"),
        _base_entry(kind="recap", blockId=""),
        _base_entry(kind="recap", author=""),
        _base_entry(kind="recap", tags=["#release"]),
        _base_entry(kind="recap", tags=["two words"]),
        _base_entry(kind="recap", tags=["x" * 33]),
        _base_entry(kind="recap", tags=[f"t{i}" for i in range(9)]),
        _base_entry(kind="recap", editedAtMs=-1),
        _base_entry(kind="recap", published="yes"),
        _base_entry(kind="recap", publishedBy=""),
        _base_entry(kind="recap", publishedAtMs=-1),
        _base_entry(kind="recap", unexpected=True),
    ]
    for bad in invalid_entries:
        assert not validator.is_valid(_history_page([bad])), bad


def test_history_examples_include_a_recap_block_case() -> None:
    [history] = [item for item in CONVERSATION_EXAMPLES if item.method == "conversations.history"]

    validate_method_example_set(CONVERSATIONS_HISTORY_SPEC, history)
    recap_case = next(case for case in history.cases if case.name == "group-page-with-recap")
    recap_entries = [entry for entry in recap_case.result["entries"] if entry["kind"] == "recap"]
    assert recap_entries
    published = next(entry for entry in recap_entries if entry.get("published") is True)
    assert published["messageId"] == published["blockId"]
    assert published["author"] == published["from"]
    assert "messageClass" not in published
    assert isinstance(published["publishedAtMs"], int)
    assert isinstance(published["publishedBy"], str)


def test_post_and_send_accept_optional_recap_kind_and_tags() -> None:
    post_validator = Draft202012Validator(CONVERSATIONS_POST_SPEC.params_schema)
    base_post = {
        "conversationId": GROUP,
        "message": "worker cut the release branch.",
        "summary": "release recap",
        "idempotencyKey": "example-recap-post-0001",
    }
    assert post_validator.is_valid(base_post)
    assert post_validator.is_valid({**base_post, "kind": "recap", "tags": ["release", "tagging"]})
    assert post_validator.is_valid({**base_post, "kind": "message"})
    for bad in (
        {**base_post, "kind": "note"},
        {**base_post, "kind": "recap", "tags": ["#release"]},
        {**base_post, "kind": "recap", "tags": ["has space"]},
        {**base_post, "kind": "recap", "tags": [f"t{i}" for i in range(9)]},
    ):
        assert not post_validator.is_valid(bad), bad

    http_send = project_http_params_schema(
        MESSAGE_SEND_SPEC.params_schema, MESSAGE_SEND_SPEC.http_binding.params_constraints
    )
    send_validator = Draft202012Validator(http_send)
    base_send = {
        "to": ["agent:alice:node:worker"],
        "message": "direct recap body",
        "summary": "direct recap",
        "idempotencyKey": "example-recap-send-0001",
    }
    assert send_validator.is_valid(base_send)
    assert send_validator.is_valid({**base_send, "kind": "recap", "tags": ["design"]})
    assert send_validator.is_valid({**base_send, "kind": "message"})
    for bad in (
        {**base_send, "kind": "note"},
        {**base_send, "kind": "recap", "tags": ["#design"]},
        {**base_send, "kind": "recap", "tags": [f"t{i}" for i in range(9)]},
    ):
        assert not send_validator.is_valid(bad), bad
