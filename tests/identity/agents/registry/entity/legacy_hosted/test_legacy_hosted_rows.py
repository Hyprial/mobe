"""agent_entity: retired host-invite rows fail closed and stay isolated."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent import Agent, AgentRegistry
from mobe.core.domain.cells.kinds.agent.registry._base import (
    HOSTED_BY_VALUES,
    RetiredHostingError,
    agent_id_for_entity_token,
)

from ..support import NODE, OWNER
from .test_squire_container_removed import OLD_TABLE


def test_host_invite_is_removed_from_allowlist_and_entity() -> None:
    assert HOSTED_BY_VALUES == ()

    with pytest.raises(RetiredHostingError) as direct:
        Agent(
            uri=f"agent:{OWNER}:{NODE}:legacy",
            actor="legacy",
            owner=OWNER,
            machine=NODE,
            entity_token="a" * 32,
            hosted_by="host-invite",
        )
    assert direct.value.code == "INVALID_ARGUMENT"
    assert "legacy" in str(direct.value)
    assert "host-invite" not in str(direct.value)

    with pytest.raises(RetiredHostingError) as from_json:
        Agent.from_json(
            {
                "actor": "legacy",
                "owner": OWNER,
                "machine": NODE,
                "uri": f"agent:{OWNER}:{NODE}:legacy",
                "entityToken": "a" * 32,
                "hostedBy": "host-invite",
            },
            "legacy",
        )
    assert from_json.value.code == "INVALID_ARGUMENT"

    local = Agent(
        uri=f"agent:{OWNER}:{NODE}:local",
        actor="local",
        owner=OWNER,
        machine=NODE,
        entity_token="b" * 32,
    )
    assert local.hosted_by is None
    payload = local.to_json()
    assert payload["hosted"] is False
    assert payload["hostedBy"] is None


def test_fresh_database_rejects_host_invite_in_agents_and_journal(
    tmp_path: Path,
) -> None:
    database = tmp_path / "agents.sqlite3"
    registry = AgentRegistry(database, owner=OWNER, machine=NODE)
    registry.close()

    with closing(sqlite3.connect(database)) as connection, connection:
        ddl = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'agents'"
        ).fetchone()[0]
        assert "host-invite" not in ddl
        journal_ddl = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' "
            "AND name = 'agent_grant_journal'"
        ).fetchone()[0]
        assert "host-invite" not in journal_ddl

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO agents "
                "(actor, owner, machine, uri, entity_token, capabilities, "
                "harness_args, created_at_ms, hosted_by) VALUES "
                "('legacy', ?, ?, ?, ?, '{}', '{}', 1, 'host-invite')",
                (OWNER, NODE, f"agent:{OWNER}:{NODE}:legacy", "a" * 32),
            )

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO agent_grant_journal "
                '(at_ms, actor, entity_token, action, grant_id, "by") '
                "VALUES (1, 'legacy', ?, 'host-invite', 'invite', 'owner')",
                ("a" * 32,),
            )

        for action in ("grant", "revoke"):
            connection.execute(
                "INSERT INTO agent_grant_journal "
                '(at_ms, actor, entity_token, action, grant_id, "by") '
                "VALUES (1, 'local', ?, ?, 'g1', 'owner')",
                ("b" * 32, action),
            )


def test_existing_host_invite_row_stays_isolated_without_deletion(
    tmp_path: Path,
) -> None:
    database = tmp_path / "agents.sqlite3"
    legacy_token = "a" * 32
    legacy_uri = f"agent:{OWNER}:{NODE}:legacy"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(OLD_TABLE)
        connection.execute(
            "INSERT INTO agents "
            "(actor, owner, machine, uri, entity_token, capabilities, "
            "harness_args, created_at_ms, hosted_by) VALUES "
            "('legacy', ?, ?, ?, ?, '{}', '{}', 1, 'host-invite'), "
            "('destroy-me', ?, ?, ?, ?, '{}', '{}', 2, NULL)",
            (
                OWNER,
                NODE,
                legacy_uri,
                legacy_token,
                OWNER,
                NODE,
                f"agent:{OWNER}:{NODE}:destroy-me",
                "b" * 32,
            ),
        )
        connection.execute(
            "CREATE TABLE agent_grant_journal ("
            "seq INTEGER PRIMARY KEY AUTOINCREMENT, at_ms INTEGER NOT NULL, "
            "actor TEXT NOT NULL, entity_token TEXT NOT NULL, "
            "action TEXT NOT NULL CHECK (action IN ('host-invite','grant','revoke')), "
            "grant_id TEXT NOT NULL, capability TEXT, scope TEXT, "
            '"by" TEXT NOT NULL, revision INTEGER, note TEXT)'
        )
        connection.execute(
            "INSERT INTO agent_grant_journal "
            '(at_ms, actor, entity_token, action, grant_id, "by") '
            "VALUES (1, 'legacy', ?, 'host-invite', 'invite', 'owner')",
            (legacy_token,),
        )

    registry = AgentRegistry(database, owner=OWNER, machine=NODE)
    try:
        assert [agent.actor for agent in registry.list()] == ["destroy-me"]
        destroy_me = registry.require("destroy-me")
        assert registry.local_actors() == (destroy_me.uri,)

        for key in ("legacy", legacy_uri, agent_id_for_entity_token(legacy_token)):
            with pytest.raises(RetiredHostingError) as denied:
                registry.get(key)
            assert denied.value.code == "INVALID_ARGUMENT"

        with pytest.raises(RetiredHostingError) as required:
            registry.require("legacy")
        assert required.value.code == "INVALID_ARGUMENT"

        with pytest.raises(RetiredHostingError):
            registry.destroy("legacy")

        with registry._db as db:
            db.execute(
                "INSERT INTO agent_secret_grants "
                "(agent,entity_token,grant_id,source,entry_id,field_name,environment_names,revision) "
                "VALUES ('legacy', ?, 'former', 'agent-private', 'old', 'value', '[]', 1)",
                (legacy_token,),
            )
        assert registry.secret_grant("legacy", "former") is None
        assert registry.record_activity("legacy") is False

        assert registry.destroy("destroy-me") is True
        assert registry.get("destroy-me") is None

        stored = registry._db.execute(  # noqa: SLF001
            "SELECT hosted_by, entity_token, uri FROM agents WHERE actor = 'legacy'"
        ).fetchone()
        assert tuple(stored) == ("host-invite", legacy_token, legacy_uri)
        journal = registry._db.execute(  # noqa: SLF001
            "SELECT action FROM agent_grant_journal WHERE actor = 'legacy'"
        ).fetchone()
        assert journal["action"] == "host-invite"
    finally:
        registry.close()


def test_nullable_token_rebuild_preserves_host_invite_marker_and_keeps_local_available(
    tmp_path: Path,
) -> None:
    database = tmp_path / "agents.sqlite3"
    legacy_uri = f"agent:{OWNER}:{NODE}:legacy"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "CREATE TABLE agents ("
            "actor TEXT PRIMARY KEY, owner TEXT NOT NULL, machine TEXT NOT NULL, "
            "uri TEXT NOT NULL UNIQUE, entity_token TEXT, cwd TEXT, config TEXT, "
            "provider TEXT, model TEXT, capabilities TEXT NOT NULL DEFAULT '{}', "
            "harness_args TEXT NOT NULL DEFAULT '{}', preferred_harness TEXT, "
            "last_harness TEXT, last_session_id TEXT, last_active_at_ms INTEGER, "
            "created_at_ms INTEGER NOT NULL, hosted_by TEXT DEFAULT NULL "
            "CHECK (hosted_by IN ('transfer-receive', 'squire-container', 'host-invite')))"
        )
        connection.execute(
            "INSERT INTO agents "
            "(actor, owner, machine, uri, entity_token, capabilities, "
            "harness_args, created_at_ms, hosted_by) VALUES "
            "('legacy', ?, ?, ?, NULL, '{}', '{}', 1, 'host-invite'), "
            "('keeper', ?, ?, ?, ?, '{}', '{}', 2, NULL)",
            (
                OWNER,
                NODE,
                legacy_uri,
                OWNER,
                NODE,
                f"agent:{OWNER}:{NODE}:keeper",
                "b" * 32,
            ),
        )

    registry = AgentRegistry(database, owner=OWNER, machine=NODE)
    try:
        keeper = registry.require("keeper")
        assert keeper.entity_token == "b" * 32
        assert [agent.actor for agent in registry.list()] == ["keeper"]
        assert registry.local_actors() == (keeper.uri,)

        stored = registry._db.execute(  # noqa: SLF001
            "SELECT hosted_by, entity_token, uri FROM agents WHERE actor = 'legacy'"
        ).fetchone()
        assert stored["hosted_by"] == "host-invite"
        assert stored["entity_token"]
        assert stored["uri"] == legacy_uri

        for key in (
            "legacy",
            legacy_uri,
            agent_id_for_entity_token(str(stored["entity_token"])),
        ):
            with pytest.raises(RetiredHostingError) as denied:
                registry.get(key)
            assert denied.value.code == "INVALID_ARGUMENT"

        with pytest.raises(RetiredHostingError):
            registry.require("legacy")
        with pytest.raises(RetiredHostingError):
            registry.destroy("legacy")
    finally:
        registry.close()
