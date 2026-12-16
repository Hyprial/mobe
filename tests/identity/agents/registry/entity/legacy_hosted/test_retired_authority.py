"""Unsupported authorities are refused per row, without dropping an existing home."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.cells.kinds.agent import AgentError, AgentRegistry

from ..support import NODE, OWNER, _close_test_applications as _close_test_applications, application
from .test_squire_container_removed import OLD_TABLE, PRE_HOST_INVITE_TABLE


@pytest.mark.parametrize("ddl", [OLD_TABLE, PRE_HOST_INVITE_TABLE], ids=["current", "rebuild"])
def test_daemon_keeps_other_agents_available(tmp_path: Path, ddl: str) -> None:
    database = tmp_path / "agents.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(ddl)
        db.executemany(
            "INSERT INTO agents(actor, owner, machine, uri, entity_token, created_at_ms, hosted_by) "
            "VALUES(?, ?, ?, ?, ?, 1, ?)",
            [
                ("former", "visitor", NODE, f"agent:visitor:{NODE}:former", "a" * 32, "transfer-receive"),
                ("keeper", OWNER, NODE, f"agent:{OWNER}:{NODE}:keeper", "b" * 32, None),
            ],
        )

    app = application(tmp_path)
    assert app.agents.require("keeper").entity_token == "b" * 32
    app.agents.create("added")
    names = {agent["actor"] for agent in app.handle("agent.list", {})["agents"]}
    assert {"keeper", "added"} <= names
    assert "former" not in names
    with pytest.raises(DaemonRequestError) as unavailable:
        app.handle("agent.get", {"name": "former"})
    assert unavailable.value.code == "AGENT_NOT_FOUND"
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("agent.create", {"name": "former"})
    assert refused.value.code == "INVALID_ARGUMENT"
    with pytest.raises(AgentError, match="former") as error:
        app._agent_registry.require("former")
    assert error.value.code == "INVALID_ARGUMENT"
    with closing(sqlite3.connect(database)) as db, db:
        assert db.execute(
            "SELECT hosted_by, entity_token FROM agents WHERE actor='former'"
        ).fetchone() == ("transfer-receive", "a" * 32)


def test_new_home_cannot_store_a_retired_authority(tmp_path: Path) -> None:
    database = tmp_path / "agents.sqlite3"
    registry = AgentRegistry(database, owner=OWNER, machine=NODE)
    try:
        registry.create("native")
    finally:
        registry.close()
    with closing(sqlite3.connect(database)) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE agents SET hosted_by='transfer-receive' WHERE actor='native'")
