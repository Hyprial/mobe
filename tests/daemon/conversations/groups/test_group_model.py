"""Group entry line format, member ids and the membership fold (slice GC1)."""

from __future__ import annotations

import base64
import itertools
import json
import random
from dataclasses import replace

import pytest

from mobe.core.domain.messaging.conversations.groups import (
    GROUP_RECORD_FORMAT,
    GroupEntry,
    ReplyTo,
    fold_group,
    member_id_for,
    ordered,
)
from mobe.core.domain.messaging.conversations.groups.model import fold_ordered
from mobe.core.domain.cells.user_agent.naming import USER_AGENT_NAME
from mobe.kernel import SUMMARY_MAX_BYTES, is_group_id_segment
from tests.daemon.conversations.groups.group_support import (
    GROUP,
    OWNER,
    REVIEWER,
    WORKER,
    added,
    created,
    left,
    message,
    removed,
)


def _line(entry: GroupEntry) -> dict:
    return json.loads(entry.to_line())


def _parse(document: dict) -> GroupEntry | None:
    return GroupEntry.from_line(json.dumps(document))


def test_the_example_ids_have_the_right_shapes() -> None:
    assert is_group_id_segment(GROUP)
    assert member_id_for(WORKER) == (WORKER, "agent")


def test_a_message_line_round_trips_with_every_optional_field() -> None:
    entry = message(
        "m1", WORKER, at=5, mentions=(REVIEWER,),
        reply_to=ReplyTo(message_id="m0", sender=OWNER, excerpt="please cut"),
    )
    document = _line(entry)
    assert document["format"] == GROUP_RECORD_FORMAT == "mobe-group-record/v1"
    assert document["entryId"] == "m1"
    assert document["from"] == WORKER
    assert document["kind"] == "message"
    assert document["mentions"] == [REVIEWER]
    assert document["replyTo"] == {"messageId": "m0", "from": OWNER, "excerpt": "please cut"}
    assert base64.b64decode(document["body"]) == b"hello"
    assert "hops" not in document
    assert GroupEntry.from_line(entry.to_line()) == entry
    assert entry.key == "m1"


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        pytest.param("两项更新 ✅", "两项更新 ✅", id="plain"),
        pytest.param("", "", id="empty"),
        pytest.param("x" * (SUMMARY_MAX_BYTES + 1), "", id="size"),
        pytest.param("before \ud83d after", "", id="unpaired"),
    ],
)
def test_group_summary_on_read(summary, expected) -> None:
    original = _line(message("m1", OWNER, at=1))
    entry = _parse({**original, "summary": summary})
    assert entry is not None
    assert (entry.summary, entry.body) == (expected, b"hello")


@pytest.mark.parametrize("summary", ["", "x" * (SUMMARY_MAX_BYTES + 1), None], ids=["empty", "size", "type"])
def test_group_summary_when_required(summary) -> None:
    document = _line(message("m1", OWNER, at=1))
    assert GroupEntry.from_line(json.dumps({**document, "summary": summary}), require_summary=True) is None


@pytest.mark.parametrize("field", ["entryId", "from", "writer", "fromAddress"])
def test_group_text_when_required(field) -> None:
    document = {**_line(message("m1", OWNER, at=1)), "summary": "更新 ✅"}
    valid = json.dumps({**document, field: "更新 ✅"})
    assert GroupEntry.from_line(valid, require_summary=True) is not None
    other = json.dumps({**document, field: "a\ud83d"})
    assert GroupEntry.from_line(other) is not None
    assert GroupEntry.from_line(other, require_summary=True) is None


@pytest.mark.parametrize("field", ["createdAtMs", "recordedAtMs"])
def test_group_time_range(field) -> None:
    document = _line(message("m1", OWNER, at=1))
    assert _parse({**document, field: 253_402_300_799_999}) is not None
    assert _parse({**document, field: 253_402_300_800_000}) is None


def test_group_summary_on_receipt() -> None:
    valid = {f"m{index}" for index in range(8)}
    lines = []
    for index in range(8):
        original = _line(message(f"m{index}", OWNER, at=index + 1))
        lines.append(json.dumps({**original, "entryId": f"older-{index}",
                                 "summary": "x" * (SUMMARY_MAX_BYTES + 1)}))
        lines.append(json.dumps({**original, "summary": "更新 ✅"}))
    decoded = [entry for line in lines if (entry := GroupEntry.from_line(line, require_summary=True)) is not None]
    assert len(decoded) == 8
    assert {entry.entry_id for entry in decoded} == valid
    assert all(entry.summary == "更新 ✅" for entry in decoded)


def test_a_system_line_round_trips() -> None:
    for entry in (created(), added(WORKER, at=2), removed(WORKER, at=3), left(WORKER, at=4)):
        assert GroupEntry.from_line(entry.to_line()) == entry
    document = _line(added(WORKER, at=2))
    assert document["messageClass"] == "system"
    assert document["system"]["event"] == "member-added"
    assert document["system"]["memberId"] == WORKER
    assert document["system"]["member"]["memberId"] == WORKER
    assert document["system"]["member"]["kind"] == "agent"
    assert set(document["system"]["member"]) == {
        "memberId", "kind", "displayName", "manager", "joinedAtMs", "addedBy", "address",
    }


@pytest.mark.parametrize(
    "field",
    ["format", "entryId", "conversationId", "kind", "messageClass", "from",
     "createdAtMs", "recordedAtMs", "writer", "intent", "summary", "payloadSha256", "body"],
)
def test_a_message_line_missing_a_required_field_is_rejected(field: str) -> None:
    document = _line(message("m1", OWNER, at=1))
    del document[field]
    assert _parse(document) is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("format", "mobe-group-record/v2"),
        ("format", "mobe-conversation-record/v1"),
        ("conversationId", "c.aaaaaaaaaaaaaaaaaaaaaaaaaa"),
        ("kind", "event"),
        ("messageClass", "noise"),
        ("intent", "notify"),
        ("createdAtMs", "1"),
        ("createdAtMs", True),
        ("payloadSha256", "nothex"),
        ("body", "!!not base64!!"),
        ("mentions", "a.x"),
        ("mentions", [1]),
        ("replyTo", {"messageId": "m0"}),
        ("fromAddress", 5),
        ("system", {"event": "created"}),
    ],
)
def test_a_message_line_with_a_bad_value_is_rejected(field: str, value: object) -> None:
    document = _line(message("m1", OWNER, at=1))
    document[field] = value
    assert _parse(document) is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda system: system.update(event="renamed"),
        lambda system: system.pop("event"),
        lambda system: system.pop("memberId"),
        lambda system: system.pop("member"),
        lambda system: system["member"].pop("kind"),
        lambda system: system["member"].update(kind="robot"),
        lambda system: system["member"].update(memberId=REVIEWER),
        lambda system: system["member"].update(manager="yes"),
    ],
)
def test_a_system_line_with_a_bad_event_is_rejected(mutate) -> None:
    document = _line(added(WORKER, at=2))
    mutate(document["system"])
    assert _parse(document) is None


def test_a_created_line_needs_a_title_and_no_body() -> None:
    document = _line(created())
    del document["system"]["title"]
    assert _parse(document) is None
    document = _line(created())
    document["body"] = ""
    assert _parse(document) is None


def test_a_body_and_body_omitted_are_exclusive() -> None:
    document = _line(message("m1", OWNER, at=1))
    document["bodyOmitted"] = "too-large"
    assert _parse(document) is None
    del document["body"]
    omitted = _parse(document)
    assert omitted is not None and omitted.body_omitted == "too-large" and omitted.body == b""


def test_unknown_optional_fields_are_tolerated() -> None:
    entry = message("m1", OWNER, at=1)
    document = _line(entry)
    document["futureField"] = {"x": 1}
    document["replyTo"] = None
    document.pop("replyTo")
    assert _parse(document) == entry
    system = _line(added(WORKER, at=2))
    system["system"]["future"] = 1
    system["system"]["member"]["future"] = 2
    assert _parse(system) == added(WORKER, at=2)


@pytest.mark.parametrize("line", ["", "not json", "[]", "null", '{"format": 1}'])
def test_garbage_lines_are_rejected(line: str) -> None:
    assert GroupEntry.from_line(line) is None


def test_member_ids() -> None:
    assert member_id_for(OWNER) == (OWNER, "user")
    assert member_id_for(f"agent:alice:host-1:{WORKER}") == (WORKER, "agent")
    assert member_id_for(f"agent:alice:host-2:{WORKER}") == (WORKER, "agent")
    assert member_id_for(WORKER) == (WORKER, "agent")


@pytest.mark.parametrize("host", ["host-1", "host-2"])
def test_any_machines_user_agent_address_is_the_owner(host: str) -> None:
    assert member_id_for(f"agent:alice:{host}:{USER_AGENT_NAME}") == (OWNER, "user")


def test_pending_merge_a_user_agent_id_form_address_is_an_agent_member() -> None:
    """Pinned for the later merge step: the pure fold recognises the name form only.

    Each machine's user agent has its own registry-minted id, so its id form is
    an ordinary agent id here; the member resolver reaches this machine's own
    instance through its registry marker before this function is asked.
    """

    ident = "a.vataro664zkhlfnya2ubzymqxq"
    assert member_id_for(f"agent:alice:host-2:{ident}") == (ident, "agent")


@pytest.mark.parametrize(
    "address",
    [
        "agent:alice:host-1:worker",
        "worker",
        "",
        "user:",
        "user:a:b",
        "adapter:lark:alice:bot",
        "route:lark:main",
        GROUP,
        "a.short",
    ],
)
def test_a_name_form_agent_or_other_address_is_refused(address: str) -> None:
    with pytest.raises(ValueError):
        member_id_for(address)


def test_fold_create_add_remove_leave() -> None:
    state = fold_group([
        created(1),
        added(WORKER, at=2),
        added(REVIEWER, at=3),
        removed(REVIEWER, at=4),
        left(WORKER, at=5),
        added(REVIEWER, at=6),
    ])
    assert state.title == "release"
    assert state.created_by == OWNER
    assert state.created_at_ms == 1
    assert [m.member_id for m in state.members] == [OWNER, REVIEWER]
    assert state.members[0].manager is True and state.members[0].kind == "user"
    assert state.members[1].joined_at_ms == 6
    assert state.member(REVIEWER) is not None and state.member(WORKER) is None


def test_departures_name_the_last_effective_removal() -> None:
    again = removed(WORKER, at=7)
    entries = [
        created(1), added(WORKER, at=2), added(REVIEWER, at=3), left(REVIEWER, at=4), removed(WORKER, at=5),
        added(WORKER, at=6, entry_id="e-back"), again, removed(WORKER, at=8),
    ]
    state = fold_ordered(ordered(reversed(entries)))
    assert state == fold_group(entries)
    assert dict(state.departures) == {REVIEWER: entries[3].entry_id, WORKER: again.entry_id}
    assert state.last_change(WORKER) == again.entry_id and state.last_change(OWNER) == entries[0].entry_id
    assert dict(fold_group(entries[:6]).departures) == {REVIEWER: entries[3].entry_id}


def test_fold_of_nothing_is_an_unknown_group() -> None:
    state = fold_group([])
    assert state.title is None and state.created_by is None and state.members == ()


def test_a_duplicate_add_keeps_the_first_record() -> None:
    state = fold_group([created(1), added(WORKER, at=2), added(WORKER, at=3)])
    assert [(m.member_id, m.joined_at_ms) for m in state.members] == [(OWNER, 1), (WORKER, 2)]


def test_removing_a_non_member_or_the_manager_changes_nothing() -> None:
    base = [created(1), added(WORKER, at=2)]
    expected = fold_group(base)
    assert fold_group([*base, removed(REVIEWER, at=3)]) == expected
    assert fold_group([*base, removed(OWNER, at=3)]) == expected
    assert fold_group([*base, left(OWNER, at=3)]) == expected


def test_a_second_created_and_entries_before_created_change_nothing() -> None:
    expected = fold_group([created(1), added(WORKER, at=2)])
    state = fold_group([
        added(REVIEWER, at=0),
        created(1),
        added(WORKER, at=2),
        created(3, title="other", entry_id="e-created-2"),
    ])
    assert state == expected


def test_the_same_entry_id_twice_counts_once() -> None:
    state = fold_group([created(1), added(WORKER, at=2), removed(WORKER, at=3),
                        added(WORKER, at=2)])
    assert [m.member_id for m in state.members] == [OWNER]


def test_out_of_order_entries_from_two_writers_converge() -> None:
    entries = [
        created(1),
        added(WORKER, at=2, writer="node-a"),
        added(REVIEWER, at=3, writer="node-b"),
        message("m1", OWNER, at=4, writer="node-b"),
        removed(WORKER, at=5),
        added(WORKER, at=6, writer="node-b", entry_id="e-readd"),
        left(REVIEWER, at=7),
    ]
    states = {fold_group(order) for order in itertools.permutations(entries)}
    assert len(states) == 1
    (state,) = states
    assert [m.member_id for m in state.members] == [OWNER, WORKER]
    assert state.member(WORKER).joined_at_ms == 6


def test_entries_from_a_removed_member_change_nothing() -> None:
    base = [created(1), added(WORKER, at=2), added(REVIEWER, at=3), removed(WORKER, at=4)]
    expected = fold_group(base)
    later = [
        message("m-late", WORKER, at=5),
        left(WORKER, at=6),
        added(WORKER, at=7, author=WORKER),
        removed(REVIEWER, at=8, author=WORKER),
    ]
    assert fold_group([*base, *later]) == expected


def test_an_agent_member_cannot_manage_members() -> None:
    base = [created(1), added(WORKER, at=2)]
    expected = fold_group(base)
    assert fold_group([*base, added(REVIEWER, at=3, author=WORKER)]) == expected
    assert fold_group([*base, removed(WORKER, at=3, author=REVIEWER)]) == expected


def _ordered_before_1667(entries):
    """The implementation that encoded every entry for its sort key, kept for comparison."""

    unique = {}
    for entry in sorted(entries, key=lambda item: (*item.order, item.to_line())):
        unique.setdefault(entry.entry_id, entry)
    return tuple(unique.values())


def _count_lines(monkeypatch) -> list[str]:
    encoded: list[str] = []
    real = GroupEntry.to_line

    def to_line(entry: GroupEntry) -> str:
        encoded.append(entry.entry_id)
        return real(entry)

    monkeypatch.setattr(GroupEntry, "to_line", to_line)
    return encoded


def test_distinct_keys_are_ordered_without_encoding_an_entry(monkeypatch) -> None:
    entries = [message(f"m{index:04}", OWNER, at=10 + index // 3) for index in range(1000)]
    random.Random(1667).shuffle(entries)
    encoded = _count_lines(monkeypatch)
    rows = ordered(entries)
    assert encoded == []
    assert [row.order for row in rows] == sorted(entry.order for entry in entries)


def test_only_entries_with_the_same_key_are_encoded(monkeypatch) -> None:
    twins = [message("twin", OWNER, at=5, text=text) for text in ("b", "a")]
    others = [message(f"m{index}", OWNER, at=index) for index in range(1, 50)]
    encoded = _count_lines(monkeypatch)
    rows = ordered([*others, *twins])
    assert set(encoded) == {"twin"}
    assert [row.entry_id for row in rows].count("twin") == 1


@pytest.mark.parametrize("seed", range(40))
def test_the_order_is_the_one_of_the_old_implementation(seed) -> None:
    pick = random.Random(seed)
    entries = []
    for index in range(pick.randrange(1, 60)):
        entry_id, at = f"m{pick.randrange(12)}", pick.randrange(1, 6)
        entries.append(message(entry_id, pick.choice((OWNER, WORKER)), at=at, text=pick.choice("abc"),
                               writer=pick.choice(("node-a", "node-b"))))
        if pick.random() < 0.2:
            entries.append(replace(entries[-1], recorded_at_ms=index))
        if pick.random() < 0.2:
            entries.append(pick.choice(entries))
    entries += [created(1), added(WORKER, at=2), added(REVIEWER, at=3), removed(WORKER, at=4)]
    pick.shuffle(entries)
    expected = _ordered_before_1667(entries)
    assert ordered(entries) == expected, f"seed {seed}"
    assert ordered(iter(entries)) == expected
    assert fold_group(entries) == fold_group(expected)
