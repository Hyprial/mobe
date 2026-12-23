"""A batch request marks its members once its answer is complete."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from mobe.kernel import ipc_errors
from ...support import (
    _close_application_domains as _close_application_domains,
    durable_application,
    register_member,
)
from .test_pending_batch import (
    _isolated_daemon_environment as _isolated_daemon_environment,
    _reader,
    _seed,
    _seed_notice,
    _wire_batch_error,
)

MEMBERS = ("first", "last")


def _arranged(tmp_path: Path):  # type: ignore[no-untyped-def]
    app = durable_application(tmp_path)
    register_member(app, "reader")
    _seed(app, message_id="first", body="b" * 20_000, created_at_ms=1)
    _seed(app, message_id="last", intent="reply", created_at_ms=2)
    _seed_notice(app, message_id="notice", created_at_ms=3)
    return app


def _ask(app) -> dict[str, object]:  # type: ignore[no-untyped-def]
    return _wire_batch_error(
        app,
        request_id="request",
        params={"actor": "reader", "sessionRef": "session-1"},
    )


def _marks(app) -> dict[str, object]:  # type: ignore[no-untyped-def]
    inbox = app._inbox  # noqa: SLF001
    reader = _reader(app)
    return {
        "marked": [name for name in MEMBERS if inbox.has_fetched(name)],
        "open": [row.message_id for row in inbox.dispatchable_messages(reader)],
        "unread": [count for _, count, _ in inbox.unfetched_recipient_stats()],
    }


def test_members_are_marked_with_the_answer(tmp_path: Path) -> None:
    app = _arranged(tmp_path)

    answer = _ask(app)

    assert answer["result"]["delivery"]["mode"] == "spill"
    assert _marks(app) == {"marked": list(MEMBERS), "open": [], "unread": []}


def test_batch_file_precedes_member_marks(tmp_path: Path) -> None:
    app = _arranged(tmp_path)
    home = Path(app._inbox_batch_actor_home(_reader(app)))  # noqa: SLF001
    batches = home / "state" / "inbox-batches"
    batches.parent.mkdir(parents=True, exist_ok=True)
    batches.write_text("file")

    answer = _ask(app)

    assert answer["error"]["code"] == ipc_errors.INBOX_BATCH_SPILL_UNAVAILABLE
    assert _marks(app) == {"marked": [], "open": list(MEMBERS), "unread": [2]}

    batches.unlink()
    items = _ask(app)["result"]["items"]

    assert [item["messageId"] for item in items] == [*MEMBERS, "notice"]
    assert _marks(app) == {"marked": list(MEMBERS), "open": [], "unread": []}


def test_batch_confirmation_commits_together(tmp_path: Path) -> None:
    app = _arranged(tmp_path)
    home = Path(app._inbox_batch_actor_home(_reader(app)))  # noqa: SLF001
    batches = home / "state" / "inbox-batches"
    with closing(sqlite3.connect(tmp_path / "inbox.sqlite3")) as connection:
        connection.execute("""
            CREATE TRIGGER refuse_notice_mark BEFORE UPDATE OF fetched_at_ms ON system_notices
            BEGIN SELECT RAISE(ABORT, 'confirmation test'); END
        """)
        answer = _ask(app)

        assert answer["error"]["code"] == ipc_errors.DAEMON_ERROR
        assert answer["error"]["message"] == "confirmation test"
        assert list(batches.glob("*.md"))
        assert _marks(app) == {"marked": [], "open": list(MEMBERS), "unread": [2]}
        assert connection.execute(
            "SELECT fetched_at_ms FROM system_notices"
        ).fetchone() == (None,)
        connection.execute("DROP TRIGGER refuse_notice_mark")

        items = _ask(app)["result"]["items"]
        assert [item["messageId"] for item in items] == [*MEMBERS, "notice"]
        assert _marks(app) == {"marked": list(MEMBERS), "open": [], "unread": []}
        assert (
            connection.execute("SELECT fetched_at_ms FROM system_notices").fetchone()[0]
            is not None
        )
