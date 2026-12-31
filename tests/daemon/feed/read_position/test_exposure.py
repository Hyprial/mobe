"""Reading a visible publication does not imply reading its hidden neighbours."""

import json

import pytest

from mobe.core.domain.messaging.interface import PersonalState
from mobe.core.runtime.ports import StorageError
from mobe.kernel import DaemonRequestError
from tests.daemon.feed.support import (
    GROUP_ID, ORG_DEV, OWNER_ID, RECAP_PUB_ID, REPLY_2_ID, WORKER_ID, build_demo_app, call,
)

FILE = "personal/block-state.blocks"


def reference(block):
    return {"conversationId": GROUP_ID, "blockId": block}


def sample():
    app, fs, space = build_demo_app()
    entries = app.conversations[GROUP_ID].entries
    original = next(row for row in entries if row["messageId"] == RECAP_PUB_ID)
    older, newer = original["messageId"], "visible-post"
    extra = {**original, "messageId": newer, "blockId": newer, "createdAtMs": original["createdAtMs"] + 10,
             "publishedAtMs": original["publishedAtMs"] + 10}
    entries.append(extra)
    return app, fs, space, older, newer, extra


def flags(app, who=OWNER_ID):
    return {item["blockId"]: item["unread"] for item in call(app, "list", who, org=ORG_DEV)["items"]}


def test_read_one_newer_post_preserves_an_unexposed_post_and_unrelated_alerts():
    app, fs, space, older, newer, _ = sample()
    assert flags(app) == {older: True, newer: True}
    before = call(app, "status", org=ORG_DEV)
    assert before == {"relatedUnread": 3, "hasUnreadPosts": True}
    assert call(app, "read", items=[reference(newer)] * 2) == {"cleared": [reference(newer)]}
    assert flags(app) == {older: True, newer: False}
    assert call(app, "get", **reference(older))["item"]["unread"]
    assert call(app, "status", org=ORG_DEV) == before
    assert flags(app, WORKER_ID) == {older: True, newer: True}
    assert call(app, "read", items=[reference(newer)]) == {"cleared": []}
    assert call(app, "read", items=[reference(older)]) == {"cleared": [reference(older)]}
    assert call(app, "status", org=ORG_DEV) == {"relatedUnread": 3, "hasUnreadPosts": False}
    assert flags(app) == {older: False, newer: False}


def test_exact_mark_cannot_hide_another_post_at_the_same_time():
    app, _, _, older, newer, extra = sample()
    extra["createdAtMs"] -= 10
    extra["publishedAtMs"] -= 10
    assert older < newer
    assert call(app, "read", items=[reference(newer)])["cleared"] == [reference(newer)]
    assert flags(app) == {older: True, newer: False}


def test_chat_can_advance_to_an_already_seen_publication_and_compact_its_marker():
    app, fs, space, older, newer, extra = sample()
    state = PersonalState(lambda: (fs, space))
    at = extra["createdAtMs"]
    call(app, "read", items=[reference(newer)])
    assert state.read(OWNER_ID).read_through(GROUP_ID) < (at, newer)
    state.mark_read(OWNER_ID, lambda: [(GROUP_ID, newer, at)])
    assert state.read(OWNER_ID).read_through(GROUP_ID) == (at, newer)
    assert not any(flags(app).values())
    assert call(app, "status", org=ORG_DEV) == {"relatedUnread": 0, "hasUnreadPosts": False}
    stored = json.loads(fs.read_text(space, FILE)[0])
    assert len(stored) == 2
    assert json.loads(stored[f"read_through:{OWNER_ID}:{GROUP_ID}"])["throughMessageId"] == newer
    assert call(app, "read", items=[reference(older), reference(newer)])["cleared"] == []


def test_invalid_batch_with_a_pending_gap_changes_nothing():
    app, fs, space, older, newer, _ = sample()
    call(app, "read", items=[reference(newer)])
    before = fs.read_text(space, FILE)[0]
    with pytest.raises(DaemonRequestError):
        call(app, "read", items=[reference(older), reference("missing")])
    assert fs.read_text(space, FILE)[0] == before
    assert flags(app) == {older: True, newer: False}


def test_reading_a_related_event_does_not_consume_another_unseen_post():
    app, _, _, older, newer, _ = sample()
    assert call(app, "read", items=[reference(REPLY_2_ID)])["cleared"] == [reference(REPLY_2_ID)]
    assert flags(app) == {older: True, newer: True}
    assert call(app, "status", org=ORG_DEV) == {"relatedUnread": 0, "hasUnreadPosts": True}


def test_advance_to_first_gap_then_compact_after_reading_the_missing_post():
    app, fs, space, first, last, extra = sample()
    entries = app.conversations[GROUP_ID].entries
    original = next(row for row in entries if row["messageId"] == first)
    middle = {**extra, "messageId": "middle", "blockId": "middle",
              "createdAtMs": extra["createdAtMs"] - 1, "publishedAtMs": extra["publishedAtMs"] - 1}
    entries[:] = [original, middle, extra]
    batch = [reference(last), reference(first)]
    assert call(app, "read", items=batch)["cleared"] == batch
    assert flags(app) == {first: False, "middle": True, last: False}
    state = PersonalState(lambda: (fs, space))
    assert state.read(OWNER_ID).read_through(GROUP_ID) == (original["createdAtMs"], first)
    assert call(app, "read", items=[reference("middle")])["cleared"] == [reference("middle")]
    assert state.read(OWNER_ID).read_through(GROUP_ID) == (extra["createdAtMs"], last)
    assert not any(flags(app).values())
    assert len(json.loads(fs.read_text(space, FILE)[0])) == 2


def test_stale_read_rechecks_publication_before_writing_an_individual_marker(monkeypatch):
    app, fs, space, _, newer, extra = sample()
    write = fs.write_text
    writes = []

    def withdraw(home, path, *args, **kwargs):
        if path == FILE:
            writes.append(path)
            extra["published"] = False
            raise StorageError("stale-write")
        return write(home, path, *args, **kwargs)

    monkeypatch.setattr(fs, "write_text", withdraw)
    with pytest.raises(DaemonRequestError) as rejected:
        call(app, "read", items=[reference(newer)])
    assert rejected.value.code == "INVALID_ARGUMENT"
    assert writes == [FILE]
    assert PersonalState(lambda: (fs, space)).read(OWNER_ID).unread(GROUP_ID, newer, extra["createdAtMs"])


@pytest.mark.parametrize(("cid", "value"), [([], "1"), (GROUP_ID, "0")])
def test_malformed_exact_read_does_not_turn_into_a_read_receipt(cid, value):
    from mobe.core.domain.messaging.interface import ViewerState

    key = "feed_read:" + json.dumps([OWNER_ID, cid, 1, "post"])
    with pytest.raises(StorageError):
        ViewerState(OWNER_ID, {key: value})
