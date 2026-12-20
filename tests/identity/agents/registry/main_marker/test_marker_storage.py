"""The main Agent marker is a registry column the daemon alone sets (#1518).

Decisions 1, 2 and 10 of the main-agent line: one ``is_main`` column with a
partial unique index (at most one main Agent per device), set only by the
mark-main command, preserved by every other write, and absent from
``Agent.to_json`` so an imported record never carries it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest

from mobe.identity import Agent, AgentRegistry


def _mark(port, name: str) -> Agent:
    return port.mark_main(name, expected_entity_token=port.require(name).entity_token)


def test_a_new_agent_is_not_main(registry, facade) -> None:
    port, actor = facade
    created = port.create("plain")
    assert created.is_main is False
    assert actor.read_agent("plain").is_main is False


def test_mark_main_is_stored_projected_and_survives_reopen(registry, facade, tmp_path) -> None:
    port, actor = facade
    port.create("mobe")
    marked = _mark(port, "mobe")
    assert marked.is_main is True
    assert port.require("mobe").is_main is True
    assert actor.read_agent("mobe").is_main is True
    assert registry.main_agent().actor == "mobe"
    reopened = AgentRegistry(tmp_path / "agents.sqlite3", owner="op", machine="node-1")
    try:
        assert reopened.require("mobe").is_main is True
    finally:
        reopened.close()


def test_a_second_main_agent_is_refused(registry, facade) -> None:
    port, _ = facade
    port.create("mobe")
    port.create("other")
    _mark(port, "mobe")
    with pytest.raises(Exception) as refused:
        _mark(port, "other")
    assert "main" in str(refused.value)
    assert port.require("other").is_main is False


def test_mark_main_is_fenced_by_incarnation(registry, facade) -> None:
    port, _ = facade
    port.create("mobe")
    with pytest.raises(Exception):
        port.mark_main("mobe", expected_entity_token="0" * 32)
    assert port.require("mobe").is_main is False


def test_ordinary_writes_keep_the_marker(registry, facade) -> None:
    port, actor = facade
    port.create("mobe")
    _mark(port, "mobe")
    current = port.require("mobe")
    saved = port.save(replace(current, cwd="/elsewhere", preferred_harness="claude"))
    assert saved.is_main is True
    assert port.compare_and_swap(saved, replace(saved, cwd=None)) is True
    port.record_session("mobe", harness="claude", session_id="s-1")
    renamed = port.rename("mobe", "helper")
    assert renamed.is_main is True
    registry.rotate_secret_authority("mobe")
    assert registry.require("mobe").is_main is True
    assert port.require("helper").is_main is True
    assert actor.read_agent("helper").is_main is True


def test_save_never_sets_or_clears_the_marker(registry) -> None:
    registry.create("plain")
    stored = registry.save(replace(registry.require("plain"), is_main=True))
    assert stored.is_main is False
    assert registry.require("plain").is_main is False
    fresh = Agent.minted(actor="inserted", owner="op", machine="node-1", is_main=True)
    assert registry.save(fresh).is_main is False
    assert registry.require("inserted").is_main is False


def test_imported_records_never_carry_the_marker(registry, facade) -> None:
    port, _ = facade
    port.create("mobe")
    main = _mark(port, "mobe")
    payload = main.to_json()
    assert "main" not in payload and "isMain" not in payload
    assert Agent.from_json({**payload, "isMain": True, "main": True}, "imported").is_main is False


def test_an_older_database_gains_the_column(tmp_path) -> None:
    path = tmp_path / "agents.sqlite3"
    first = AgentRegistry(path, owner="op", machine="node-1")
    first.create("old")
    first.close()
    with sqlite3.connect(path) as connection:
        connection.execute("DROP INDEX IF EXISTS agents_main")
        connection.execute("ALTER TABLE agents DROP COLUMN is_main")
    reopened = AgentRegistry(path, owner="op", machine="node-1")
    try:
        assert reopened.require("old").is_main is False
        assert reopened.main_agent() is None
    finally:
        reopened.close()
