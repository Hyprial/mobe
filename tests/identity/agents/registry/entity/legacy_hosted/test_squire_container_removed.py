"""Retired Squire records stay isolated and keep their original markers."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent import Agent, AgentRegistry
from mobe.core.domain.cells.kinds.agent.registry._base import RetiredHostingError

from ..support import NODE, OWNER

OLD_TABLE = (
    "CREATE TABLE agents ("
    "actor TEXT PRIMARY KEY, owner TEXT NOT NULL, machine TEXT NOT NULL, "
    "uri TEXT NOT NULL UNIQUE, entity_token TEXT NOT NULL UNIQUE, cwd TEXT, config TEXT, "
    "provider TEXT, model TEXT, capabilities TEXT NOT NULL DEFAULT '{}', "
    "harness_args TEXT NOT NULL DEFAULT '{}', preferred_harness TEXT, "
    "last_harness TEXT, last_session_id TEXT, last_active_at_ms INTEGER, "
    "created_at_ms INTEGER NOT NULL, hosted_by TEXT DEFAULT NULL "
    "CHECK (hosted_by IN ('transfer-receive', 'squire-container', 'host-invite')))"
)


def _old_database(database: Path) -> None:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(OLD_TABLE)
        connection.execute(
            "INSERT INTO agents "
            "(actor, owner, machine, uri, entity_token, capabilities, "
            "harness_args, created_at_ms, hosted_by) VALUES "
            "('boxed', ?, ?, ?, 'token-1', '{}', '{}', 1, 'squire-container'), "
            "('keeper', ?, ?, ?, 'token-2', '{}', '{}', 2, NULL)",
            (OWNER, NODE, f"agent:{OWNER}:{NODE}:boxed",
             OWNER, NODE, f"agent:{OWNER}:{NODE}:keeper"),
        )


def test_the_entity_refuses_the_retired_hosting_authority() -> None:
    with pytest.raises(RetiredHostingError):
        Agent(
            uri=f"agent:{OWNER}:{NODE}:boxed",
            actor="boxed",
            owner=OWNER,
            machine=NODE,
            entity_token="token-1",
            hosted_by="squire-container",
        )


def test_a_fresh_database_refuses_the_value_in_sql(tmp_path: Path) -> None:
    database = tmp_path / "agents.sqlite3"
    registry = AgentRegistry(database, owner=OWNER, machine=NODE)
    registry.close()

    with closing(sqlite3.connect(database)) as connection, connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO agents "
                "(actor, owner, machine, uri, entity_token, capabilities, "
                "harness_args, created_at_ms, hosted_by) VALUES "
                "('boxed', ?, ?, ?, 'token-1', '{}', '{}', 1, 'squire-container')",
                (OWNER, NODE, f"agent:{OWNER}:{NODE}:boxed"),
            )


def test_an_old_database_with_the_row_fails_loud_naming_it(tmp_path: Path) -> None:
    database = tmp_path / "agents.sqlite3"
    _old_database(database)

    registry = AgentRegistry(database, owner=OWNER, machine=NODE)
    try:
        assert [agent.actor for agent in registry.list()] == ["keeper"]
        with pytest.raises(RetiredHostingError) as raised:
            registry.require("boxed")
    finally:
        registry.close()

    assert "boxed" in str(raised.value)
    assert "squire-container" not in str(raised.value)


PRE_HOST_INVITE_TABLE = OLD_TABLE.replace(
    "('transfer-receive', 'squire-container', 'host-invite')",
    "('transfer-receive', 'squire-container')",
)
NULLABLE_TOKEN_TABLE = OLD_TABLE.replace(
    "entity_token TEXT NOT NULL UNIQUE",
    "entity_token TEXT",
)


def test_a_rebuilt_database_keeps_the_row_isolated(
    tmp_path: Path,
) -> None:
    database = tmp_path / "agents.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(NULLABLE_TOKEN_TABLE)
        connection.execute(
            "INSERT INTO agents "
            "(actor, owner, machine, uri, entity_token, capabilities, "
            "harness_args, created_at_ms, hosted_by) VALUES "
            "('boxed', ?, ?, ?, 'token-1', '{}', '{}', 1, 'squire-container'), "
            "('keeper', ?, ?, ?, 'token-2', '{}', '{}', 2, NULL)",
            (OWNER, NODE, f"agent:{OWNER}:{NODE}:boxed",
             OWNER, NODE, f"agent:{OWNER}:{NODE}:keeper"),
        )

    registry = AgentRegistry(database, owner=OWNER, machine=NODE)
    try:
        assert [agent.actor for agent in registry.list()] == ["keeper"]
        with pytest.raises(RetiredHostingError):
            registry.require("boxed")
    finally:
        registry.close()

    with closing(sqlite3.connect(database)) as connection, connection:
        rows = connection.execute(
            "SELECT actor, hosted_by FROM agents ORDER BY actor"
        ).fetchall()
        assert rows == [("boxed", "squire-container"), ("keeper", None)]
