"""UC01 freezes the three installed states reused by the UC09 cutover exercise."""

import sqlite3
from contextlib import closing

import pytest

from tests.daemon.conversations.user_target.user_target_support import boot_with_user_agent
from tests.support.golden.app import golden_daemon as golden_daemon

from .historical_delivery import archive, check_archived_bodies, install_databases, install_segments
from .installed_cases import delivered_installation, guest_installation, unknown_installation


def test_delivered_installation(tmp_path, monkeypatch) -> None:
    delivered_installation(tmp_path, monkeypatch)


@pytest.mark.parametrize("column", ["ref", "payload_sha256", "cell_id"])
def test_history_index_must_identify_the_archived_record(tmp_path, column):
    install_databases(tmp_path)
    install_segments(tmp_path)
    message_id = archive()["delivery"]["messageId"]
    assert check_archived_bodies(tmp_path, message_id) == ["inbox", "sender_copies"]
    with closing(sqlite3.connect(tmp_path / "state" / "conversation-records.sqlite3")) as db, db:
        changed = db.execute(f"UPDATE records SET {column}=? WHERE source=? AND position=?", ("different", "sender_copies", 2))
        assert changed.rowcount == 1
    with pytest.raises(AssertionError):
        check_archived_bodies(tmp_path, message_id)


def test_unknown_push_reopens_original_receipt(golden_daemon, monkeypatch) -> None:
    unknown_installation(boot_with_user_agent(golden_daemon, monkeypatch), monkeypatch)


def test_guest_has_no_trusted_home_binding(tmp_path) -> None:
    guest_installation(tmp_path / "guest-home")
