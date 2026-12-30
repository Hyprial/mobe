"""What the Codex scenario writes down about its first turn; no Codex is started."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "contract" / "e2e"))

import _codex_first_turn as first_turn  # noqa: E402


@pytest.fixture(autouse=True)
def short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(first_turn, "LOG_SECONDS", 0.2)


def test_a_log_that_is_written_late_is_waited_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home" / "agents" / "x"
    home.mkdir(parents=True)
    database = home / "logs_2.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE logs (ts INTEGER, body TEXT)")
    connection.close()

    def written(_seconds: float) -> None:
        with sqlite3.connect(database) as later:
            later.execute("INSERT INTO logs VALUES (5, 'mcp server_name=mobe Service initialized as client')")
        later.close()

    monkeypatch.setattr(first_turn, "LOG_SECONDS", 5.0)
    monkeypatch.setattr(first_turn.time, "sleep", written)
    rows = first_turn.keep_codex_log(tmp_path, tmp_path / "logs")
    assert first_turn.server_facts(rows)["serverReadyAt"] == "1970-01-01T00:00:05.000+00:00"


def test_only_rows_about_tool_servers_are_kept(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home" / "agents" / "x"
    (home / "log").mkdir(parents=True)
    with sqlite3.connect(home / "logs_2.sqlite") as database:
        database.execute("CREATE TABLE logs (ts INTEGER, target TEXT, message TEXT)")
        database.executemany("INSERT INTO logs VALUES (?, ?, ?)", [(1, "codex_mcp_startup", "ready"), (2, "codex_core", "private words")])
    database.close()
    (home / "log" / "tui.log").write_text("00:01 mcp server up\n00:02 private words\n")
    kept = tmp_path / "scripted-model" / "state" / "logs"

    assert [row["ts"] for row in first_turn.keep_codex_log(tmp_path, kept)] == [1]
    printed = capsys.readouterr().out
    assert "codex_mcp_startup" in printed and "00:01 mcp server up" in printed and "private words" not in printed
    assert [json.loads(row)["ts"] for row in next(kept.glob("*.jsonl")).read_text().splitlines()] == [1]


def test_no_log_is_said_and_is_no_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert first_turn.keep_codex_log(tmp_path, tmp_path / "logs") == []
    assert "tool servers: 0" in capsys.readouterr().out


def test_a_server_that_failed_is_told_apart_from_one_that_was_ready() -> None:
    other = {"ts": 1, "ts_nanos": 0, "body": "server_task{server_name=codex_tui}: Service initialized as client"}
    ready = {"ts": 2, "ts_nanos": 500_000_000, "body": "server_task{server_name=mobe}: Service initialized as client"}
    failed = {"ts": 3, "ts_nanos": 0, "body": 'MCP server startup failed server_name="mobe" error=closed'}
    assert first_turn.server_facts([other]) == {"serverReadyAt": None, "serverFailed": False}
    assert first_turn.server_facts([other, ready]) == {"serverReadyAt": "1970-01-01T00:00:02.500+00:00", "serverFailed": False}
    assert first_turn.server_facts([failed])["serverFailed"] is True


@pytest.mark.parametrize("read", [True, False])
def test_the_second_message_counts_as_read_only_with_its_text(monkeypatch: pytest.MonkeyPatch, read: bool) -> None:
    requests: list[object] = [{"input": "first"}]

    def command(*args: str) -> None:
        requests.append({"input": args[-2] if read else "typed line only"})

    monkeypatch.setattr(first_turn, "SECOND_MESSAGE_SECONDS", 0.2)
    assert first_turn.second_message(SimpleNamespace(command=command), "driver", "codex", requests) is read
