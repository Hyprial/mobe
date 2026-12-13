# Decision (S9 layer F3, 2026-12-09): the interactive_sessions and
# pending_session_agent_effects tables are deleted. A store opened on a home
# written before S9 drops both tables, so a session registered on v0.5.5.5
# leaves no desired row behind and `agent config rebind` sees the agent as
# quiescent (KP-238 closes). The legacy rows are seeded with the old DDL so
# this test does not depend on any code that still knows those tables.
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.agent.migration.actor import config_rebind_quiescence
from mobe.core.runtime.agent.desired_state import DesiredState, DesiredStateStore

_ACTOR = "agent:owner:node:legacy-codex"

_LEGACY_TABLES = """
CREATE TABLE IF NOT EXISTS interactive_sessions (
    actor TEXT PRIMARY KEY,
    cwd TEXT NOT NULL,
    command_json TEXT NOT NULL,
    source TEXT NOT NULL,
    session_ref TEXT,
    runtime TEXT,
    channel_confirmed INTEGER NOT NULL,
    channel_build_version TEXT,
    channel_protocol_version INTEGER,
    owner_fence INTEGER,
    channel_lease_digest TEXT,
    tmux_session TEXT,
    process_pid INTEGER,
    process_identity TEXT
);
CREATE TABLE IF NOT EXISTS pending_session_agent_effects (
    effect_id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    actor TEXT NOT NULL,
    harness TEXT,
    runtime TEXT,
    session_id TEXT
);
"""


def _seed_legacy_rows(tmp_path: Path) -> Path:
    path = tmp_path / "desired-state.json"
    DesiredStateStore(path).save(DesiredState())
    database = tmp_path / "lifecycle-operations.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript(_LEGACY_TABLES)
        connection.execute(
            "INSERT INTO interactive_sessions(actor, cwd, command_json, source, "
            "session_ref, runtime, channel_confirmed) VALUES (?, ?, ?, ?, ?, ?, 0)",
            (_ACTOR, str(tmp_path), json.dumps(["codex", "--remote"]),
             "codex-app-server", "legacy-codex-session", "codex_interactive"),
        )
        connection.execute(
            "INSERT INTO pending_session_agent_effects(effect_id, correlation_id, "
            "operation, actor, harness, runtime, session_id) "
            "VALUES ('effect-1', 'corr-1', 'bind', ?, 'codex', 'codex_interactive', "
            "'legacy-codex-session')",
            (_ACTOR,),
        )
    return path


def _tables(database: Path) -> set[str]:
    with closing(sqlite3.connect(database)) as connection:
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }


def test_a_legacy_interactive_row_no_longer_blocks_config_rebind(tmp_path: Path) -> None:
    restarted = DesiredStateStore(_seed_legacy_rows(tmp_path))
    agent = SimpleNamespace(actor="legacy-codex", uri=_ACTOR)
    proof = config_rebind_quiescence(
        agent,
        desired_state=restarted,
        liveness=SimpleNamespace(verdict=lambda *_: False, binding=lambda *_: None),
        runtime_launches=SimpleNamespace(
            active_for=lambda *_: False, destroy_reserved=lambda *_: False
        ),
    )

    assert proof["desiredRows"] == []
    assert proof["quiescent"] is True, proof


def test_store_open_drops_the_retired_session_tables(tmp_path: Path) -> None:
    path = _seed_legacy_rows(tmp_path)
    state = DesiredStateStore(path).load()

    assert {"interactive_sessions", "pending_session_agent_effects"}.isdisjoint(
        _tables(tmp_path / "lifecycle-operations.sqlite3")
    )
    document = state.to_json()
    assert document["interactiveSessions"] == []
    assert "pendingSessionAgentEffects" not in document


@pytest.mark.parametrize("count", [0, 2])
def test_store_warns_once_if_pending_effects_will_be_discarded(tmp_path: Path, count: int) -> None:
    path = _seed_legacy_rows(tmp_path)
    with closing(sqlite3.connect(tmp_path / "lifecycle-operations.sqlite3")) as db, db:
        db.execute("DELETE FROM pending_session_agent_effects")
        db.executemany(
            "INSERT INTO pending_session_agent_effects(effect_id, correlation_id, operation, actor) "
            "VALUES (?, 'correlation', 'bind', ?)",
            [(str(i), _ACTOR) for i in range(count)],
        )

    DesiredStateStore(path)
    DesiredStateStore(path)

    log = tmp_path / "logs" / "daemon.jsonl"
    records = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    warnings = [row for row in records if row["event"] == "desired_state.discarding_session_effects"]
    assert [(row["level"], row["discardCount"], row["guide"]) for row in warnings] == (
        [("warn", count, "docs/guides/migration-interactive-sessions-retired.md")] if count else []
    )
