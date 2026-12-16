"""Foreign addresses and retired authorities cannot claim a local agent."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent.registry._base import (
    Agent,
    AgentError,
    AgentNotFoundError,
    RetiredHostingError,
)
from mobe.core.domain.cells.kinds.agent.registry._core import AgentRegistry


# Exact agents DDL from origin/intg/transfer@73b0b936, before hosted_by.
# Do not build the old database from the current schema: that misses upgrades.
OLD_AGENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    actor TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    machine TEXT NOT NULL,
    uri TEXT NOT NULL UNIQUE,
    cwd TEXT,
    provider TEXT,
    model TEXT,
    capabilities TEXT NOT NULL DEFAULT '{}',
    harness_args TEXT NOT NULL DEFAULT '{}',
    preferred_harness TEXT,
    last_harness TEXT,
    last_session_id TEXT,
    created_at_ms INTEGER NOT NULL
);
"""


@pytest.fixture(params=[False, True], ids=["fresh", "upgraded"])
def registry(tmp_path: Path, request: pytest.FixtureRequest):
    database = tmp_path / "agents.sqlite3"
    if request.param:
        with sqlite3.connect(database) as db:
            db.executescript(OLD_AGENTS_SCHEMA)
            db.execute(
                "INSERT INTO agents (actor, owner, machine, uri, created_at_ms) "
                "VALUES (?, ?, ?, ?, ?)",
                ("native", "target-owner", "target-node",
                 "agent:target-owner:target-node:native", 1),
            )
    result = AgentRegistry(database, owner="target-owner", machine="target-node")
    try:
        yield result
    finally:
        result.close()


def foreign_record(*, owner: str = "source-owner", machine: str = "target-node") -> Agent:
    return Agent(
        actor="worker", owner=owner, machine=machine,
        uri=f"agent:{owner}:{machine}:worker", hosted_by=None,
        created_at_ms=123,
    )


def seed_storage(registry: AgentRegistry, record: Agent) -> None:
    """Storage/upgrade fixture, not an authorized application write path.

    Exercise reserved authorities and foreign-machine records with actual DDL,
    without adding a production squire setup or save-authorization backdoor.
    """
    with sqlite3.connect(registry.database) as db:
        db.execute("DELETE FROM agents WHERE actor = ?", (record.actor,))
        db.execute(*registry._insert_statement(record))


def test_explicit_migration_defaults_native_rows_to_null(registry: AgentRegistry) -> None:
    native = registry.get("native") or registry.create("native")
    assert native.hosted_by is None
    with sqlite3.connect(registry.database) as db:
        columns = {row[1]: row for row in db.execute("PRAGMA table_info(agents)")}
        assert columns["hosted_by"][2] == "TEXT"
        assert db.execute("SELECT hosted_by FROM agents").fetchall() == [(None,)]
    # Opening an already upgraded database is idempotent and preserves data.
    reopened = AgentRegistry(registry.database, owner=registry.owner, machine=registry.machine)
    try:
        assert reopened.require("native") == native
    finally:
        reopened.close()


@pytest.mark.parametrize(
    ("owner", "machine"),
    [("source-owner", "target-node"), ("target-owner", "other-node"),
     ("source-owner", "other-node")],
)
def test_foreign_uri_without_hosting_authority_never_resolves(
    registry: AgentRegistry, owner: str, machine: str,
) -> None:
    record = foreign_record(owner=owner, machine=machine)
    assert registry.local_actor(record.uri) is None
    with pytest.raises(AgentNotFoundError):
        registry.require(record.uri)
    registry.create("worker")
    assert registry.local_actor(record.uri) is None
    seed_storage(registry, record)
    assert registry.local_actor(record.uri) is None
    assert registry.local_actor("agent:unrelated:other-node:worker") is None


def test_create_rejects_foreign_uri_without_minting_a_native_alias(
    registry: AgentRegistry,
) -> None:
    # Acceptance (d): create must validate before normalize_actor loses owner.
    with pytest.raises(AgentError, match="cannot create foreign agent"):
        registry.create("agent:source-owner:target-node:worker")
    assert registry.get("worker") is None
    assert registry.local_actor("agent:source-owner:target-node:worker") is None


def test_native_name_resolution_is_unchanged(registry: AgentRegistry) -> None:
    uri = "agent:target-owner:target-node:worker"
    assert registry.local_actor(uri) == "worker"
    assert registry.local_actor("worker") == "worker"
    assert registry.uri_for("worker") == uri
    assert registry.uri_for("unregistered") == "agent:target-owner:target-node:unregistered"
    assert registry.local_actor("agent:worker") is None
    assert registry.local_actor("invalid name") is None


def test_native_creation_uses_uri_leaf_parser_at_runtime(
    registry: AgentRegistry,
) -> None:
    native = registry.create("worker")

    assert native.actor == "worker"
    assert native.uri == f"agent:target-owner:target-node:{native.agent_id}"
    assert registry.uri_for("worker") == registry.uri_for(native.uri) == native.uri
    assert Agent.from_json(native.to_json(), "agent") == native


def test_destroy_rejects_unrelated_foreign_uri(
    registry: AgentRegistry,
) -> None:
    record = registry.create("worker")
    assert not registry.destroy("agent:unrelated:target-node:worker")
    assert registry.get("worker") is not None
    assert registry.destroy(record.uri)
    assert registry.get("worker") is None
    assert registry.local_actor(record.uri) is None
    with pytest.raises(AgentNotFoundError):
        registry.require(record.uri)


def test_save_rejects_incarnation_change(registry: AgentRegistry) -> None:
    native = registry.create("worker")
    current = registry.rotate_secret_authority("worker")
    assert current.agent_id != native.agent_id
    assert current.entity_token != native.entity_token
    assert current.uri != native.uri
    assert registry.local_actor(native.uri) is None
    for stale in (foreign_record(), native):
        with pytest.raises(AgentError, match="save cannot change an agent incarnation"):
            registry.save(stale)
    assert registry.require("worker") == current
    assert registry.save(replace(current, cwd="/updated")).hosted_by is None


def test_legacy_json_is_not_a_hosting_authority(tmp_path: Path) -> None:
    import json

    legacy = tmp_path / "agents"
    legacy.mkdir()
    path = legacy / "worker.json"
    payload = foreign_record().to_json()
    payload["hosted"] = True
    payload["hostedBy"] = "host-invite"
    with pytest.raises(RetiredHostingError) as retired:
        Agent.from_json(payload, "agent")
    assert retired.value.code == "INVALID_ARGUMENT"
    path.write_text(json.dumps(payload))
    registry = AgentRegistry(tmp_path / "agents.sqlite3", owner="target-owner", machine="target-node")
    try:
        assert registry.list() == ()
        assert registry.imported_legacy == ()
        assert path.exists()
    finally:
        registry.close()


def test_hosting_authority_enum_enforced(registry: AgentRegistry) -> None:
    with pytest.raises(RetiredHostingError) as refused:
        replace(foreign_record(), hosted_by="agent-create")
    assert refused.value.code == "INVALID_ARGUMENT"
    registry.create("native-for-enum")
    with sqlite3.connect(registry.database) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE agents SET hosted_by='agent-create'")
