# Decisions (#2464, 2026-12-25):
# - Codex leaves a tool server out of a turn when that server is not ready in time. Two times settle whether this is why
#   an Agent did not read its first message: when Codex had mobe's server ready, and when it first asked the model.
# - The first time is only in Codex's own log. Its rows go to the scenario's log folder and, shortened, to the output,
#   because the scenario removes its folder. Which rows exist depends on the Codex version, so none found is said.
# - A second message in the same session shows whether only the first turn is affected.
# - Codex can also fail to start mobe's server at all. That is told apart from a server that was only late, because on a
#   test machine it means that the machine is not set up like an installation.
# - Codex writes its log some time after the event, so a quick run waits for the rows about mobe's server, 20 s at most.
#   How many rows the log had at all is printed too, because "nothing about mobe" and "nothing yet" look the same.
# - All of this only observes. It adds NOTE lines and never a RESULT.
"""Why Codex did or did not have mobe's tools in its first turn."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _daemon_runner import IsolatedDaemon  # noqa: E402

SHOWN_ROWS = 60
SECOND_MESSAGE_SECONDS = 60.0
LOG_SECONDS = 20.0
_ABOUT_TOOLS = re.compile(r"mcp|tool_catalog", re.IGNORECASE)


def note(text: str) -> None:
    print(f"NOTE E2E-012 {text}", flush=True)


def log_rows(database: Path) -> list[dict[str, Any]]:
    """The rows about tool servers in one of Codex's log databases, oldest first."""

    found = []
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5)
    try:
        connection.row_factory = sqlite3.Row
        tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            if "log" not in table:
                continue
            for row in connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid'):
                values = {key: row[key] for key in row.keys() if isinstance(row[key], (str, int, float))}
                if _ABOUT_TOOLS.search(json.dumps(values)):
                    found.append(values)
    finally:
        connection.close()
    return found


def server_facts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """When Codex had mobe's tool server ready (None: its log does not say), and whether its start failed."""

    texts = [(row, " ".join(str(value) for value in row.values() if isinstance(value, str))) for row in rows]
    ready = [
        row for row, text in texts
        if re.search(r"server_name=\"?mobe\b", text) and "Service initialized as client" in text and "ts" in row
    ]
    first = min((row["ts"] + row.get("ts_nanos", 0) / 1e9 for row in ready), default=None)
    return {
        "serverReadyAt": first and datetime.fromtimestamp(first, UTC).isoformat(timespec="milliseconds"),
        "serverFailed": any(re.search(r"startup failed server_name=\"?mobe\b", text) for _, text in texts),
    }


def codex_databases(root: Path) -> list[Path]:
    return [path for path in sorted(root.rglob("*.sqlite")) if "agents" in path.parts]


def count_rows(database: Path) -> dict[str, int]:
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5)
    try:
        tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {name: connection.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] for name in tables if "log" in name}
    finally:
        connection.close()


def await_server_rows(root: Path) -> None:
    """Wait until Codex's log says that mobe's server was ready or failed, or the time is over."""

    deadline = time.monotonic() + LOG_SECONDS
    while time.monotonic() < deadline:
        rows: list[dict[str, Any]] = []
        for database in codex_databases(root):
            try:
                rows.extend(log_rows(database))
            except sqlite3.Error:
                continue
        facts = server_facts(rows)
        if facts["serverReadyAt"] or facts["serverFailed"]:
            return
        time.sleep(0.5)


def keep_codex_log(root: Path, folder: Path) -> list[dict[str, Any]]:
    """Copy what Codex logged below *root* to *folder*, print the rows about tool servers and return the database's."""

    await_server_rows(root)
    folder.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    found: list[dict[str, Any]] = []
    for index, database in enumerate(codex_databases(root)):
        try:
            note(f"codex-log {database.name} rows in all: {count_rows(database)}")
            found.extend(log_rows(database))
            rows = [json.dumps(row) for row in log_rows(database)]
        except sqlite3.Error as error:
            note(f"codex-log {database.name} not readable: {type(error).__name__}")
            continue
        if rows:
            (folder / f"codex-{index}.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
        lines.extend(rows)
    for index, file in enumerate(sorted(root.rglob("*.log"))):
        if "agents" in file.parts and folder not in file.parents:
            shutil.copyfile(file, folder / f"codex-{index}.log")
            text = file.read_text(encoding="utf-8", errors="replace").splitlines()
            lines.extend(line for line in text if _ABOUT_TOOLS.search(line))
    note(f"codex-log rows about tool servers: {len(lines)}")
    for line in lines[:SHOWN_ROWS]:
        note(f"codex-log {line[:400]}")
    return found


def model_requests(log: Path) -> list[dict[str, Any]]:
    if not log.is_file():
        return []
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return [row for row in rows if row["event"] == "request"]


def second_message(daemon: IsolatedDaemon, sender: str, to: str, requests: list[object]) -> bool:
    """Send one more message and say whether the model was handed its text, which only ``harness_read`` returns."""

    word = f"SECOND{time.time_ns()}"
    before = len(requests)
    daemon.command("message", "send", "--from", sender, "--to", to, "--conversation", f"second-{word}",
                   "--summary", "second message", word, "--json")
    deadline = time.monotonic() + SECOND_MESSAGE_SECONDS
    while time.monotonic() < deadline:
        if any(word in json.dumps(body) for body in requests[before:]):
            return True
        time.sleep(0.5)
    return False


def explain(daemon: IsolatedDaemon, sender: str, to: str, provider: Any) -> None:
    """After a first message without an answer: is a second one read, and what do the two clocks say."""

    read = second_message(daemon, sender, to, provider.request_bodies)
    note(f"second-message read={read}")
    for row in model_requests(provider.log):
        note(f"model-request {row['time']} canRead={row['canRead']} typedLine={row['typedLine']} tools={row['tools']}")
