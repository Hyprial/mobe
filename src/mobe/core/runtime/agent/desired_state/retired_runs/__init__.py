"""What older versions stored about Agents that ran without a terminal (#2464).

Every Agent except Jev now runs in a terminal.  When a store with such rows
opens, each row becomes the row of a terminal whose program ended by itself:
``status`` is ``stopped``, and the program, folder, model and arguments stay.
Nothing starts it on its own; the user's start or a new message does, like for
any Agent that is not running.  An Agent the user had stopped has no row, so it
stays stopped.

- The old stop dropped the row only when it ended the program.  When the old
  daemon died before that, the lifecycle journal still has the unfinished stop,
  and ``members_being_stopped`` drops the row now.  Only the newest operation
  of that member counts, and only a stop that was meant to last:
  ``lifecycle-down:`` without ``keepIntent``, mostly the user's.  The first
  operation that does not say whom it is about ends the search, because it
  could be a newer start: a row is kept rather than dropped on a guess.
- The conversation is not continued.  ``replaced_sessions`` keeps the old id,
  so that the next start can say so; that start takes it out.
- The lifecycle resource and receipts are dropped.  An unfinished old receipt
  would otherwise count for the new start, because both use one resource key.
- Arguments that a terminal refuses or that only work without one are dropped:
  for Codex the ones that switch approvals off, for Claude the ones of its
  print mode.
- A row that another program already took over is dropped, so the member keeps
  one row and a message knows what to start.
- Rows and documents that are damaged are left to the normal checks.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from mobe.kernel import DECLARED_HARNESSES, WORKER_HARNESS, StateDatabase

NEW_CONVERSATION_NOTE = "The earlier conversation is not continued; a new one was opened."
SCHEMA = """
CREATE TABLE IF NOT EXISTS replaced_sessions (
    harness TEXT NOT NULL, member TEXT NOT NULL, session_ref TEXT NOT NULL,
    PRIMARY KEY (harness, member)
);
"""
_OLD_NAMES = {"cc": "claude"}
_RETIRED = frozenset({*DECLARED_HARNESSES, *_OLD_NAMES} - {WORKER_HARNESS})
_NAMES = ",".join(f"'{name}'" for name in sorted(_RETIRED))
_RETIRED_ROW = f"headless=1 AND harness IN ({_NAMES})"
_STORED_HARNESS = "provider"
_RETIRED_RESOURCE = (
    "domain='harness' AND CASE WHEN json_valid(payload_json) THEN "
    f"json_extract(payload_json,'$.headless')=1 AND json_extract(payload_json,'$.{_STORED_HARNESS}') IN ({_NAMES}) END"
)
_LASTING_STOP = "lifecycle-down:"
_CELL_EFFECT = "cell-reconcile:"
_CODEX_BYPASS = frozenset({"--yolo", "--dangerously-bypass-approvals-and-sandbox"})
_CODEX_APPROVAL = frozenset({"-a", "--ask-for-approval"})
_CLAUDE_PRINT_VALUES = frozenset({"--input-format", "--output-format", "--max-turns", "--max-budget-usd"})
_CLAUDE_PRINT_FLAGS = frozenset({"--include-partial-messages", "--replay-user-messages"})


def remember_replaced_sessions(state_db: StateDatabase) -> bool:
    """Keep the old conversation ids; whether there is anything old to convert."""

    if not state_db.exists():
        return False
    with state_db.read() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        found = [
            table for table, where in (("harnesses", _RETIRED_ROW), ("lifecycle_resources", _RETIRED_RESOURCE))
            if table in tables and db.execute(f"SELECT 1 FROM {table} WHERE {where} LIMIT 1").fetchone()
        ]
    if "harnesses" in found:
        with state_db.transaction(schema=SCHEMA) as db:
            db.execute(
                "INSERT OR REPLACE INTO replaced_sessions SELECT CASE harness WHEN 'cc' THEN 'claude' ELSE harness END, "
                f"COALESCE(NULLIF(member,''),name), session_ref FROM harnesses WHERE {_RETIRED_ROW} "
                "AND session_ref IS NOT NULL"
            )
    return bool(found)


def members_being_stopped(state_db: StateDatabase) -> frozenset[tuple[str, str, str]]:
    """The old runs, as (harness, name, member), whose lasting stop the old daemon did not finish."""

    stopped = set()
    with state_db.read() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lifecycle_operations'").fetchone() is None:
            return frozenset()
        waiting = {
            (str(row[0]), str(row[1])) for row in db.execute(
                f"SELECT name, COALESCE(NULLIF(member,''),name) FROM harnesses WHERE {_RETIRED_ROW}")
        }
        journal = db.execute(
            "SELECT substr(operation_id, 1, ?) = ? AND state IN ('running', 'compensating'), "
            "CAST(request_json AS BLOB) FROM lifecycle_operations "
            "WHERE substr(operation_id, 1, ?) != ? ORDER BY rowid DESC",
            (len(_LASTING_STOP), _LASTING_STOP, len(_CELL_EFFECT), _CELL_EFFECT))
        for unfinished_stop, request in journal:
            if not waiting:
                break
            operation = _operation_facts(request)
            if operation is None:
                break
            kind, keeps_intent, members = operation
            harness, *member = members[0]
            if unfinished_stop and kind == "deactivate" and not keeps_intent and tuple(member) in waiting:
                stopped.add((_OLD_NAMES.get(harness, harness), *member))
            waiting.difference_update((name, member) for _, name, member in members)
    return frozenset(stopped)


def _operation_facts(request: bytes) -> tuple[str, bool, list[tuple[str, str, str]]] | None:
    """Kind, whether the daemon meant to start it again, and (harness, name, member) of a saved operation."""

    try:
        raw = json.loads(request)
        specs = [raw["target"], *([raw["source"]] if raw.get("source") is not None else [])]
        members = [(spec["harness"]["provider"], spec["harness"]["name"],
                    spec["harness"].get("member") or spec["harness"]["name"]) for spec in specs]
        facts = raw["kind"], raw["target"].get("keepIntent") is True, members
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return None
    texts = [facts[0], *(text for member in members for text in member)]
    return facts if all(isinstance(text, str) and text for text in texts) else None


def take_replaced_session(state_db: StateDatabase, harness: str, member: str) -> str | None:
    """The conversation id this member had without a terminal, once."""

    if not state_db.exists():
        return None
    key = (harness, member)
    with state_db.transaction(schema=SCHEMA) as db:
        row = db.execute("SELECT session_ref FROM replaced_sessions WHERE harness=? AND member=?", key).fetchone()
        if row is not None:
            db.execute("DELETE FROM replaced_sessions WHERE harness=? AND member=?", key)
    return None if row is None else str(row[0])


def ended_terminals(record: dict[str, Any]) -> dict[str, Any]:
    """The same document with every run without a terminal turned into an ended terminal."""

    result = dict(record)
    launches, resources = record.get("providers"), record.get("lifecycleResources")
    receipts = record.get("lifecycleReceipts")
    if isinstance(launches, list) and any(map(_retired, launches)):
        result["providers"] = [
            _ended(row) if _retired(row) else row for row in launches
            if not (_retired(row) and row.get("status") == "stopped" and _taken_over(row, launches))
        ]
    if isinstance(resources, list):
        dropped = [row for row in resources if isinstance(row, dict) and _retired(row.get("payload"))]
        keys = [(row.get("domain"), row.get("resourceKey")) for row in dropped]
        if dropped:
            result["lifecycleResources"] = [row for row in resources if row not in dropped]
        if dropped and isinstance(receipts, list):
            result["lifecycleReceipts"] = [
                row for row in receipts
                if not isinstance(row, dict) or (row.get("domain"), row.get("resourceKey")) not in keys
            ]
    return result


def _retired(row: object) -> bool:
    return isinstance(row, dict) and row.get("headless") is True and _harness(row) in _RETIRED


def _harness(row: Mapping[str, Any]) -> str:
    return str(row.get("harness") or row.get("provider"))


def _member(row: Mapping[str, Any]) -> tuple[object, object]:
    return row.get("name"), row.get("member") or row.get("name")


def _taken_over(row: Mapping[str, Any], rows: list[Any]) -> bool:
    return any(
        isinstance(other, dict) and _member(other) == _member(row) and _harness(other) != _harness(row)
        and other.get("status") != "stopped" for other in rows
    )


def _ended(row: Mapping[str, Any]) -> dict[str, Any]:
    ended = {key: value for key, value in row.items() if key != "sessionRef"}
    ended.update(headless=False, status="stopped")
    if isinstance(row.get("args"), list):
        ended["args"] = _terminal_args(_harness(row), row["args"])
    return ended


def _terminal_args(harness: str, args: list[Any]) -> list[Any]:
    harness = _OLD_NAMES.get(harness, harness)
    kept: list[Any] = []
    index = 0
    while index < len(args):
        token = args[index]
        name, inline, value = token.partition("=") if isinstance(token, str) else ("", "", "")
        takes_next = not inline and index + 1 < len(args)
        value = value if inline else args[index + 1] if takes_next else ""
        if harness == "codex" and name in _CODEX_APPROVAL and value == "never":
            index += 2 if takes_next else 1
        elif harness == "claude" and name in _CLAUDE_PRINT_VALUES:
            index += 2 if takes_next else 1
        elif (harness == "codex" and name in _CODEX_BYPASS) or (harness == "claude" and name in _CLAUDE_PRINT_FLAGS):
            index += 1
        else:
            kept.append(token)
            index += 1
    return kept


__all__ = [
    "NEW_CONVERSATION_NOTE",
    "ended_terminals",
    "members_being_stopped",
    "remember_replaced_sessions",
    "take_replaced_session",
]
