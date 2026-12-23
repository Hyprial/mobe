# Decision record (d-main-agent-impl, 2026-12-20, #1518):
# - The device's main Agent is marked by the ``is_main`` column of the agents
#   table, added in place like ``display_name``.  A partial unique index holds
#   the invariant "at most one main Agent per device" in the schema itself.
# - Only ``mark_main`` sets the column, fenced by the Agent incarnation, and
#   nothing clears it: ``save`` never writes it (the INSERT leaves the default
#   0 and the upsert does not list it), so a caller-built record can neither
#   claim nor drop the marker.  ``Agent.to_json`` leaves it out, so teleport,
#   landing and ``from_json`` imports arrive unmarked.
"""The main Agent marker of the agent registry."""

from __future__ import annotations

import sqlite3

from .._base import Agent, AgentError, AgentNotFoundError

MAIN_INDEX = "agents_main"


class MainAgentExistsError(AgentError):
    """Another Agent on this device already carries the main marker."""


def ensure_main_schema(connection: sqlite3.Connection) -> None:
    """Add the marker column and its one-per-device index."""

    columns = {row[1] for row in connection.execute("PRAGMA table_info(agents)")}
    if "is_main" not in columns:
        connection.execute("ALTER TABLE agents ADD COLUMN is_main INTEGER NOT NULL DEFAULT 0")
    connection.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS {MAIN_INDEX} ON agents(is_main) WHERE is_main = 1"
    )


def stored_is_main(row: sqlite3.Row) -> bool:
    """The marker of a full ``agents`` row; a projection without the column is not main."""

    return "is_main" in row.keys() and bool(row["is_main"])


class _RegistryMainMarkerMixin:
    def main_agent(self) -> Agent | None:
        """The Agent carrying the main marker on this device, if any."""

        with self._lock:
            row = self._db.execute("SELECT * FROM agents WHERE is_main = 1").fetchone()
        return None if row is None else self._row_agent(row)

    def mark_main(self, actor: str, *, expected_entity_token: str) -> Agent:
        """Mark *actor* as the device's main Agent; idempotent for the same Agent."""

        name = self.actor_key(actor)
        with self._lock, self._db:
            row = self._db.execute(
                "SELECT entity_token, is_main FROM agents WHERE actor = ?", (name,)
            ).fetchone()
            if row is None:
                raise AgentNotFoundError(name)
            if str(row["entity_token"]) != expected_entity_token:
                raise AgentError(f"agent {name!r} changed before it was marked main")
            if not bool(row["is_main"]):
                self._refuse_planned_names(name)
                holder = self._db.execute(
                    "SELECT actor FROM agents WHERE is_main = 1"
                ).fetchone()
                if holder is not None:
                    raise MainAgentExistsError(
                        f"agent {str(holder['actor'])!r} is already this device's main Agent"
                    )
                try:
                    self._db.execute("UPDATE agents SET is_main = 1 WHERE actor = ?", (name,))
                except sqlite3.IntegrityError as error:
                    raise MainAgentExistsError(
                        "another Agent became this device's main Agent"
                    ) from error
        return self.require(name)
