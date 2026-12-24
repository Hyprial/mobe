"""Codex finds its conversations again after mobe moved its home (#2673)."""

import sqlite3
from contextlib import closing

import pytest

from mobe.core.edge.adapters.harness.codex.launch.saved_paths import correct_saved_paths

FILE = "sessions/2026/12/24/rollout-{}.jsonl"


def database(home, rows, columns="id TEXT PRIMARY KEY, rollout_path TEXT, title TEXT"):
    with closing(sqlite3.connect(home / "state_5.sqlite")) as connection, connection:
        connection.execute(f"CREATE TABLE threads ({columns})")
        connection.executemany("INSERT INTO threads VALUES (?, ?, 'kept')", rows)


def saved(home):
    with closing(sqlite3.connect(home / "state_5.sqlite")) as connection:
        return {row[0]: row[1:] for row in connection.execute("SELECT * FROM threads")}


@pytest.fixture
def homes(tmp_path):
    old, new = tmp_path / "sessions" / "old", tmp_path / "sessions" / "new"
    for name in ("talk", "archived"):
        path = new / (FILE.format(name) if name == "talk" else "archived_sessions/rollout-archived.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
    return old, new


def test_paths_of_the_old_home_point_to_the_files_of_the_new_one(homes):
    old, new = homes
    archived = "archived_sessions/rollout-archived.jsonl"
    database(new, [("talk", str(old / FILE.format("talk"))), ("archived", str(old / archived))])
    correct_saved_paths(new)
    after = saved(new)
    assert after == {"talk": (str(new / FILE.format("talk")), "kept"), "archived": (str(new / archived), "kept")}
    correct_saved_paths(new)
    assert saved(new) == after


def test_a_path_without_a_file_here_and_a_correct_path_stay(homes):
    old, new = homes
    rows = [("gone", str(old / FILE.format("gone"))), ("fine", str(new / FILE.format("fine"))), ("odd", "elsewhere"),
            ("up", str(old / "sessions/../../secret"))]
    database(new, rows)
    correct_saved_paths(new)
    assert {key: value[0] for key, value in saved(new).items()} == dict(rows)


def test_an_unknown_layout_is_left_alone(homes):
    old, new = homes
    database(new, [("talk", str(old / FILE.format("talk")))], "id TEXT, file TEXT, title TEXT")
    correct_saved_paths(new)
    assert saved(new) == {"talk": (str(old / FILE.format("talk")), "kept")}


def test_a_damaged_or_locked_database_does_not_stop_the_others(homes, caplog):
    old, new = homes
    database(new, [("talk", str(old / FILE.format("talk")))])
    (new / "state_4.sqlite").write_bytes(b"not a database" * 100)
    (new / "state_3.sqlite").write_bytes((new / "state_5.sqlite").read_bytes())
    with closing(sqlite3.connect(new / "state_3.sqlite")) as other:
        other.execute("BEGIN EXCLUSIVE")
        correct_saved_paths(new)
    assert saved(new) == {"talk": (str(new / FILE.format("talk")), "kept")}
    assert "state_3.sqlite" in caplog.text and "state_4.sqlite" in caplog.text


def test_a_home_without_a_database_needs_nothing(tmp_path):
    correct_saved_paths(tmp_path)
    assert not list(tmp_path.iterdir())
