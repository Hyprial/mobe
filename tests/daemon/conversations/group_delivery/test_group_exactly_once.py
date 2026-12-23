"""Each woken member gets its row once, across retries and restarts (slice GC4).

Draft §4.3 on one machine: the row id and idempotency key derive from
``(group, entry, member)``, so the inbox's own dedup makes every repeat a
no-op; the restart pass reads the group documents and creates the rows a
stopped daemon never created, once.  Entries older than the inbox's dedup
window are never delivered, so an acknowledged row is never re-created.
"""

from __future__ import annotations

import json
from dataclasses import replace
from uuid import NAMESPACE_URL, uuid5

import pytest

from mobe.core.domain.messaging.inbox.service.core import InboxServiceCoreMixin
from mobe.kernel import SUMMARY_MAX_BYTES
from tests.daemon.conversations.group_delivery.delivery_support import (
    batch,
    group_daemon,
    group_rows,
    make_group,
    reply,
    row_ids,
    send,
    sweep,
    woken,
    write_unannounced,
)
from tests.support.golden.app import golden_daemon as golden_daemon


def test_the_row_id_is_per_group_entry_and_member(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha",))

    sent = send(booted, group, "please cut the release", key="once-id-1",
                mentions=[booted.agent_id("alpha")])

    (row,) = group_rows(booted, "alpha", group)
    member = booted.agent_id("alpha")
    assert row.message_id == str(uuid5(
        NAMESPACE_URL, f"mobe:group-row:{group}:{sent['messageId']}:{member}"))
    assert row.idempotency_key == f"group:{group}:{sent['messageId']}:{member}"


def test_a_replayed_send_gives_no_second_row(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha", "beta"))
    mentions = [booted.agent_id("alpha"), booted.agent_id("beta")]
    send(booted, group, "please cut the release", key="once-replay-1", mentions=mentions)
    first = {name: row_ids(booted, name, group) for name in ("alpha", "beta")}

    again = send(booted, group, "please cut the release", key="once-replay-1", mentions=mentions)

    assert again["deliveries"][0]["duplicate"] is True
    assert {name: row_ids(booted, name, group) for name in ("alpha", "beta")} == first
    assert all(len(ids) == 1 for ids in first.values())


def test_a_restart_between_entry_and_rows_creates_them_once(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha", "beta"))
    booted.advance()
    write_unannounced(booted, group, "written before the stop", entry_id="entry-crash-1",
                      at_ms=booted.daemon.clock.ms(),
                      mentions=(booted.agent_id("alpha"), booted.agent_id("beta")))
    assert group_rows(booted, "alpha") == [] and group_rows(booted, "beta") == []

    sweep(booted)
    sweep(booted)

    for name in ("alpha", "beta"):
        assert len(group_rows(booted, name, group)) == 1, name
        assert woken(booted, name)


def _row_id(group: str, entry: str, member: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"mobe:group-row:{group}:{entry}:{member}"))


def _actor(app) -> str:
    snapshot = app._inbox._coordinator._cell.snapshot()
    return f"{snapshot.generation}/{snapshot.state.value}/{snapshot.failures_in_window}"


OLDER_SUMMARIES = {
    "long": "x" * (SUMMARY_MAX_BYTES + 1),
    "unpaired": "\ud83d",
}


@pytest.mark.parametrize("count", [1, 4, 8])
@pytest.mark.parametrize("summary_kind", sorted(OLDER_SUMMARIES))
def test_group_catch_up_reads_older_records(golden_daemon, monkeypatch, count, summary_kind) -> None:
    from mobe.core.app.application.messaging.inbox_surface.groups.requests import group_log
    from mobe.core.domain.messaging.conversations.record.blocks import update_blocks
    from tests.daemon.conversations.conversation_support import home_space

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha", "beta"))
    booted.advance()
    first, second = booted.agent_id("alpha"), booted.agent_id("beta")
    regular = send(booted, group, "常规消息 ✅", key="regular", mentions=[first, second])["messageId"]
    older = {}
    for index in range(count):
        entry = write_unannounced(booted, group, f"older {index}", entry_id=f"older-{index}",
                                  at_ms=booted.daemon.clock.ms(), mentions=(first, second))
        older[entry.entry_id] = replace(entry, summary=OLDER_SUMMARIES[summary_kind]).to_line()
    space = home_space(booted.fs)
    assert space is not None
    update_blocks(booted.fs, space, group, lambda values: values.update(older))
    stored = {entry.entry_id: entry for entry in group_log(booted.app).read(group) if not entry.system}
    assert set(stored) == {regular, *older}
    sent_rows = {name: row_ids(booted, name, group) for name in ("alpha", "beta")}
    assert sent_rows == {"alpha": [_row_id(group, regular, first)], "beta": [_row_id(group, regular, second)]}
    before = _actor(booted.app)

    sweep(booted)
    sweep(booted)

    expected = {name: sorted(_row_id(group, entry, member) for entry in stored)
                for name, member in (("alpha", first), ("beta", second))}
    assert len({row for ids in expected.values() for row in ids}) == 2 * (count + 1)
    assert {name: sorted(row_ids(booted, name, group)) for name in ("alpha", "beta")} == expected
    summaries = {(row.conversation_id, json.loads(row.payload)["groupMessageId"]): row.summary
                 for name in ("alpha", "beta") for row in group_rows(booted, name, group)}
    assert summaries == {(group, regular): "常规消息 ✅", **{(group, entry): "" for entry in older}}
    assert all(stored[key].summary == "" for key in older)
    assert all(woken(booted, name) for name in ("alpha", "beta"))
    assert _actor(booted.app) == before == "1/running/0"


def test_a_second_pass_after_the_ack_creates_nothing(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha",))
    send(booted, group, "please cut the release", key="once-acked-1",
         mentions=[booted.agent_id("alpha")])
    (row,) = group_rows(booted, "alpha", group)
    batch(booted, "alpha")
    reply(booted, "alpha", row.message_id, "done")
    assert group_rows(booted, "alpha") == []

    sweep(booted)

    assert group_rows(booted, "alpha") == []


def test_the_pass_skips_entries_older_than_the_dedup_window(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha",))
    write_unannounced(booted, group, "too old to deliver", entry_id="entry-old-1",
                      at_ms=booted.daemon.clock.ms(),
                      mentions=(booted.agent_id("alpha"),))
    booted.advance(InboxServiceCoreMixin.dedup_window_ms + 1)

    sweep(booted)

    assert group_rows(booted, "alpha") == []


def test_the_row_window_is_the_inbox_dedup_window() -> None:
    from mobe.core.app.application.messaging.inbox_surface.groups.delivery import (
        ROW_WINDOW_MS,
    )

    assert ROW_WINDOW_MS == InboxServiceCoreMixin.dedup_window_ms


def test_the_daemon_start_runs_the_pass_on_its_own_thread(golden_daemon, monkeypatch) -> None:
    import inspect

    from mobe.core.app.composition.conversations import group_delivery, wiring

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha",))
    booted.advance()
    write_unannounced(booted, group, "written before the stop", entry_id="entry-start-1",
                      at_ms=booted.daemon.clock.ms(),
                      mentions=(booted.agent_id("alpha"),))

    thread = group_delivery.start_group_catch_up(booted.app)
    assert thread is not None and thread.name == group_delivery.CATCH_UP_THREAD
    thread.join(10)
    assert not thread.is_alive()
    assert group_delivery.start_group_catch_up(booted.app) is None
    group_delivery.close_group_catch_up(booted.app)

    assert len(group_rows(booted, "alpha", group)) == 1
    source = inspect.getsource(wiring.compose_conversation_recorder)
    assert "start_group_catch_up(app)" in source
    assert "close_group_catch_up(app)" in inspect.getsource(wiring.close_conversation_recorder)


def test_a_member_added_after_an_entry_gets_no_row_for_it(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha",))
    booted.advance()
    write_unannounced(booted, group, "before beta joined", entry_id="entry-early-1",
                      at_ms=booted.daemon.clock.ms(),
                      mentions=(booted.agent_id("alpha"), booted.agent_id("beta")))
    booted.advance()
    from tests.daemon.conversations.group_delivery.delivery_support import handle

    handle(booted, "conversations.members.add", conversationId=group, member="beta",
           idempotencyKey="add-beta-late")

    sweep(booted)

    assert len(group_rows(booted, "alpha", group)) == 1
    assert group_rows(booted, "beta") == []


def test_the_pass_without_a_local_transport_raises(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    monkeypatch.setattr(booted.app, "_local_delivery", None)

    with pytest.raises(RuntimeError):
        sweep(booted)
