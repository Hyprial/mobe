from dataclasses import dataclass

import pytest

from mobe.core.app.application.messaging.inbox_surface.history import history_answer


@dataclass(frozen=True)
class Row:
    created_at_ms: int
    message_id: str


@pytest.mark.parametrize("first_page_has_entries", [False, True])
def test_terminal_after_cursor_cannot_skip_a_concurrent_append(first_page_has_entries):
    rows = [Row(1, "first")]
    scope = {"participant": "user:op", "conversation_id": "example", "project": lambda row: row.message_id}

    def read(*, after=None, newest_first=False, limit):
        visible = [row for row in rows if after is None or row.created_at_ms > after[0]]
        return (visible[::-1] if newest_first else visible)[:limit]

    initial = history_answer({"mode": "tail"}, read=read, **scope)
    if first_page_has_entries:
        rows.append(Row(2, "already visible"))
    late = Row(3, "concurrent append")

    def racing_read(**kwargs):
        visible = read(**kwargs)
        if "after" in kwargs:
            rows.append(late)
        return visible

    page = history_answer({"mode": "after", "cursor": initial["headCursor"]}, read=racing_read, **scope)
    assert page["nextCursor"] is None
    assert page["entries"] == (["already visible"] if first_page_has_entries else [])
    resumed = history_answer({"mode": "after", "cursor": page["headCursor"]}, read=read, **scope)
    assert resumed["entries"] == [late.message_id]
