"""The home of an earlier release, with one Agent for which no model was ever chosen.

``restart_world`` makes the Agent and its row with the real daemon.  With no daemon
running, ``leave_it_as_released`` then puts the row into the table of an earlier release:

- ``v0.5.6.2``: definition copied from ``desired_state/sqlite.py`` at tag v0.5.6.2.  That
  release filled ``containerized`` with 0 and ``container_image`` with NULL for these Agents.
- ``0.5.7rc3``: definition copied from the same file at commit
  b6a24d5069297c50a8174fce4c940b9244347e08 on dev.  It has no container columns and still
  wrote ``headless`` 1 for an Agent without a terminal.

A start without a model left ``model``, ``model_vendor`` and ``model_binding_json`` empty in
both.  ``root_state.schema_version`` is 3 and ``shadow_schema_version`` is 1 in both and
today.

``background`` is a row of ``--headless`` or of the page, ``terminal`` one of a plain
``mobe agent start``.  The settings of Codex hold a made-up key, so a missing sign-in is
not what keeps it from starting.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

from mobe.kernel import write_private_file_atomic

from ..restart_world import World

_V0562 = """
CREATE TABLE harnesses (
    harness TEXT NOT NULL, name TEXT NOT NULL, member TEXT NOT NULL DEFAULT '',
    headless INTEGER NOT NULL, args_json TEXT NOT NULL, ownership TEXT NOT NULL,
    nickname TEXT, cwd TEXT, endpoint TEXT, session_ref TEXT, command_json TEXT NOT NULL,
    turn_timeout_seconds REAL, idle_timeout_seconds REAL, containerized INTEGER NOT NULL,
    pinned_owner TEXT, container_image TEXT, model_vendor TEXT, model TEXT,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'failed', 'stopped')), model_binding_json TEXT, PRIMARY KEY (harness, name, member)
)
"""
_RC3 = """
CREATE TABLE harnesses (
    harness TEXT NOT NULL, name TEXT NOT NULL, member TEXT NOT NULL DEFAULT '',
    headless INTEGER NOT NULL, args_json TEXT NOT NULL, ownership TEXT NOT NULL,
    nickname TEXT, cwd TEXT, endpoint TEXT, session_ref TEXT, command_json TEXT NOT NULL,
    turn_timeout_seconds REAL, idle_timeout_seconds REAL,
    pinned_owner TEXT, model_vendor TEXT, model TEXT,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'failed', 'stopped')), model_binding_json TEXT, PRIMARY KEY (harness, name, member)
)
"""
RELEASES = {"v0.5.6.2": (_V0562, {"containerized": 0, "container_image": None}), "0.5.7rc3": (_RC3, {})}


def released_world(home, harness: str, ran_in: str, release: str = "0.5.7rc3", *, runs: bool = False) -> World:
    """A World that has not started; with *runs* the old program is still in its terminal."""
    world = World(home, "writer", harness)
    if harness == "codex":
        _sign_in(world)
    if runs:
        world.start_host()
        world.run_program_before_the_restart()
    leave_it_as_released(world, background=ran_in == "background", release=release)
    return world


def _sign_in(world: World) -> None:
    context = world.app._agent_session_domains.agent.prepare_runtime_context(
        "writer", world.harness, world.row.cwd, None, legacy_reporter=world.app._report_legacy_agent_home)
    write_private_file_atomic(
        context.roots.native_root / "auth.json", b'{"auth_mode":"apikey","OPENAI_API_KEY":"made-up"}', exclusive=True)


def leave_it_as_released(world: World, *, background: bool, release: str) -> None:
    table, more = RELEASES[release]
    path = world.app.state_db.path
    world.app._close()
    world.app._close_home_lease()
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        row, = (dict(row) for row in db.execute("SELECT * FROM harnesses"))
        assert (row["model"], row["model_vendor"], row["model_binding_json"]) == (None, None, None), row
        row.update(headless=int(background), **more)
        db.execute("DROP TABLE harnesses")
        db.execute(table)
        columns = [column[1] for column in db.execute("PRAGMA table_info(harnesses)")]
        assert set(more) <= set(columns) and set(columns) <= set(row), (columns, sorted(row))
        ordered = {column: row[column] for column in columns}
        db.execute(
            f"INSERT INTO harnesses({', '.join(ordered)}) VALUES({', '.join('?' * len(ordered))})",
            tuple(ordered.values()),
        )
        db.execute(
            "UPDATE lifecycle_resources SET payload_json=json_set(payload_json, '$.headless', json(?)) "
            "WHERE domain='harness'", ("true" if background else "false",))
    world.app = world._daemon()
