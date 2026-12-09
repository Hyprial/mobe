# Decision record (S9 layer D, 2026-12-08):
# - The shared CLI front-launch runtime (runtime context projection, the
#   `agent.runtime-launch.*` custody wrapper, the session-ref publisher and the
#   foreground TUI wait) is deleted with the launchers that used it. The daemon
#   owns interactive launches through `agent.start`; this module keeps the
#   plugin-warning and actor-name helpers `mobe agent start` still calls.
"""Interactive-start helpers shared by ``mobe agent start``."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import JsonObject, _append_warning
from mobe.cli.output import warn
from mobe.error import codes
from mobe.kernel import agent_uri_actor


def _plugin_skip_warnings(skipped: Sequence[Any]) -> list[JsonObject]:
    return [
        {
            "code": "PLUGIN_SKIPPED",
            "message": f"plugin {item.name!r} was not loaded: {item.reason}",
            "data": {"plugin": item.name, "reason": item.reason},
        }
        for item in skipped
    ]


def _announce_plugin_skips(warnings: Sequence[JsonObject]) -> None:
    for warning in warnings:
        warn(f"mobe: warning: {warning['message']}", json_output=False)


def _with_plugin_warnings(
    result: JsonObject, warnings: Sequence[JsonObject]
) -> JsonObject:
    for warning in warnings:
        _append_warning(result, warning)
    return result


def _interactive_actor_name(name: str) -> str:
    """Reduce ``--name`` to the bare actor name; validation only, never mint.

    The value that outlives a launch -- the mcp-config JSON and the channel
    argv -- is the operator's input, not a derived address: the daemon's
    boundary (``_canonical_interactive_actor``) mints the canonical
    four-segment URI per call from its own current owner/node, so an owner
    change never strands a still-running channel on a stale spelling. A
    four-segment URI still passes validation and reduces to its short name.
    """
    services = get_services()

    if ":" not in name:
        return name
    short = agent_uri_actor(name)
    if short is not None:
        return short
    raise services.CliError(
        codes.INVALID_ARGUMENT,
        f"--name {name!r} is neither a bare actor name nor a canonical "
        "agent:<owner>:<machine>:<actor> URI",
    )
