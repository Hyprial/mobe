"""Live programs in the stand-in terminal host, as an earlier daemon left them (#2951)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import uuid4

from mobe.core.app.terminals.client.rpc import HcClient
from mobe.core.app.terminals.supervisor.naming import member_terminal_labels, member_terminal_name
from tests.daemon.routing.presence.restart_world import World

ROLES = {"claude": ("tui",), "pi": ("tui",), "codex": ("app-server", "tui")}


def _run(world: World, *, harness: str = "claude", member: str = "editor", agent_id: str | None = None,
         without: str | None = None) -> list[Any]:
    """Live programs of one launch, one per terminal of that kind of Agent."""
    launch, before = uuid4().hex, len(world.programs)
    for role in ROLES[harness]:
        identity = agent_id or world.agent.agent_id, member, role
        labels = {**member_terminal_labels(*identity, "digest"), "mobe.launch_id": launch}
        world.terminal = HcClient(world.endpoint).terminal_run(
            [harness], labels=labels, name=member_terminal_name(*identity)).address
        world.host._terminals[world.terminal].labels.pop(without, None)
    return world.programs[before:]


def _restart(world: World, *, harness: str = "claude", row: bool = True) -> None:
    """The next daemon over a row saved as stopped, or over none; a row that exists would keep its status."""
    world.app.desired_state.remove_harness("claude", world.agent.actor, "editor")
    if row:
        world.app.desired_state.upsert_harness(replace(world.row, harness=harness, status="stopped"))
    world.reopen()
    world.restart_daemon()
    assert world.stored() == ("stopped" if row else None)


def _stop(world: World, **more: Any) -> dict[str, Any]:
    return world._answer("agent.stop", {"name": "writer", **more})


def _alive(programs: list[Any]) -> list[bool]:
    return [program.poll() is None for program in programs]
