"""Unsupported authorities are refused per row, without dropping an existing home."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.core.domain.cells.kinds.agent.registry._base import RetiredHostingError

from ..support import NODE, OWNER, _close_test_applications as _close_test_applications, application
from .test_squire_container_removed import (
    NULLABLE_TOKEN_TABLE,
    OLD_TABLE,
    PRE_HOST_INVITE_TABLE,
)


@pytest.mark.parametrize(
    ("ddl", "authority"),
    [
        (OLD_TABLE, "transfer-receive"),
        (OLD_TABLE, "host-invite"),
        (OLD_TABLE, "squire-container"),
        (PRE_HOST_INVITE_TABLE, "transfer-receive"),
        (NULLABLE_TOKEN_TABLE, "host-invite"),
    ],
    ids=[
        "current-transfer-receive",
        "current-host-invite",
        "current-squire-container",
        "pre-host-invite-transfer-receive",
        "rebuild-host-invite",
    ],
)
def test_daemon_keeps_other_agents_available(
    tmp_path: Path, ddl: str, authority: str
) -> None:
    database = tmp_path / "agents.sqlite3"
    former_uri = f"agent:visitor:{NODE}:former"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(ddl)
        db.executemany(
            "INSERT INTO agents(actor, owner, machine, uri, entity_token, created_at_ms, hosted_by) "
            "VALUES(?, ?, ?, ?, ?, 1, ?)",
            [
                ("former", "visitor", NODE, former_uri, "a" * 32, authority),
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
    with pytest.raises(RetiredHostingError, match="former") as error:
        app._agent_registry.require("former")  # noqa: SLF001
    assert error.value.code == "INVALID_ARGUMENT"
    with closing(sqlite3.connect(database)) as db, db:
        assert db.execute(
            "SELECT hosted_by, entity_token, uri FROM agents WHERE actor='former'"
        ).fetchone() == (authority, "a" * 32, former_uri)


@pytest.mark.parametrize(
    "authority",
    ["transfer-receive", "host-invite", "squire-container"],
)
def test_new_home_cannot_store_a_retired_authority(
    tmp_path: Path, authority: str
) -> None:
    database = tmp_path / "agents.sqlite3"
    registry = AgentRegistry(database, owner=OWNER, machine=NODE)
    try:
        registry.create("native")
    finally:
        registry.close()
    with closing(sqlite3.connect(database)) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "UPDATE agents SET hosted_by = ? WHERE actor = 'native'",
            (authority,),
        )
