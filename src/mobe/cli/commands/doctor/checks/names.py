"""Read-only diagnostics for legacy agent/adapter name collisions.

Decision: a bootstrap refusal code makes the check NOT-EVALUABLE only when the
daemon's probed phase is ``bootstrap`` (the ``daemon status`` pattern).  Dev
tolerated nothing but ``DaemonUnavailableError`` (offline read); a serving
daemon's refusal (``CALLER_NOT_AUTHORIZED``, ``METHOD_NOT_FOUND``), invalid
response, internal error or restoring state, and a failed probe, still abort
doctor loudly rather than become a warn with a wrong explanation.

Decision (PR 2941 second review): the owner's user agent (reserved name
``mobe-user``, marked by the ``template: user`` capability fact) is not
a collision.  It has no harness and no desired-state row and is never
started or stopped by name, so it cannot cause the adapter/worker confusion
this check exists for.  Online, ``agent.list`` already leaves it out;
offline, the registry read drops the names of marked records.  An ordinary
agent that holds the name is still reported in both modes.  ``agent.list``
rows carry the local name as a bare ``actor``; it counts as the name.

Decision (KP-285, t1rd 2026-12-07): each of the three warn rows carries an
action written here, because this module produces the row. A bootstrap daemon
needs an account, so the action is the login. An offline read that failed
names the two files it reads, under this home rather than a fixed path. A
collision names the adapter to remove and the name to re-add it under; doctor
still renames nothing itself.
"""
import json
import sqlite3

from mobe.kernel import ipc_errors, parse_agent_uri
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.daemon.commands import (
    BOOTSTRAP_REFUSAL_CODES,
    confirmed_bootstrap_refusal,
)


USER_AGENT_MARKER = ("template", "user")
"""The capability fact of the owner's user agent; ``agent.list`` hides its record."""
_RENAMED_SUFFIX = "-feishu"


def _agent_name(row: object) -> str | None:
    if not isinstance(row, dict):
        return None
    name = row.get("name")
    if isinstance(name, str) and name:
        return name
    actor = row.get("actor")
    if isinstance(actor, str) and actor and ":" not in actor:
        return actor
    if isinstance(actor, str) and actor:
        parsed = parse_agent_uri(actor)
        return parsed[2] if parsed is not None else None
    return None


def _online_names(services) -> tuple[set[str], set[str]]:
    agents = services.runtime.request("agent.list", {})
    adapters = services.runtime.request("adapter.list", {})
    if not isinstance(agents, dict) or not isinstance(agents.get("agents"), list):
        raise services.CliError("INVALID_RESPONSE", "agent.list must return agents")
    if not isinstance(adapters, dict) or not isinstance(adapters.get("adapters"), list):
        raise services.CliError("INVALID_RESPONSE", "adapter.list must return adapters")
    agent_names = {name for row in agents["agents"] if (name := _agent_name(row))}
    adapter_names = {
        row["name"]
        for row in adapters["adapters"]
        if isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"]
    }
    return agent_names, adapter_names


def _offline_names(services) -> tuple[set[str], set[str]]:
    """B06 offline-only read; callers must have observed DAEMON_UNAVAILABLE."""

    from mobe.identity import AgentRegistry
    from mobe.kernel import ChannelConfiguration

    path = services._mobe_home() / "channels.json"
    if not path.exists():
        return set(), set()
    channels = ChannelConfiguration.from_json(json.loads(path.read_text(encoding="utf-8")))
    database = services._state_dir() / "agents.sqlite3"
    names = AgentRegistry.local_names(database)
    hidden = AgentRegistry.local_names_with_capability(database, *USER_AGENT_MARKER)
    return set(names) - set(hidden), {item.name for item in channels.gateways}


def name_collision_check() -> dict[str, object] | None:
    services = get_services()
    try:
        agent_names, adapter_names = _online_names(services)
    except ipc_errors.DaemonUnavailableError:
        try:
            agent_names, adapter_names = _offline_names(services)
        except (OSError, ValueError, sqlite3.Error) as offline_error:
            channels = services._mobe_home() / "channels.json"
            registry = services._state_dir() / "agents.sqlite3"
            return {"name": "agent-adapter-name-collision", "status": "warn",
                    "detail": f"Could not check local name collisions: {type(offline_error).__name__}",
                    "action": {
                        "command": f"cat {channels}",
                        "description": (
                            "No daemon is running and the local name records "
                            f"could not be read ({type(offline_error).__name__}). "
                            f"Check that {channels} is complete, valid JSON, then "
                            f"that {registry} is an intact SQLite database "
                            f"(`sqlite3 {registry} .schema`); rerun doctor after "
                            "repairing whichever one is broken."
                        ),
                    }}
    except services.CliError as refusal:
        if refusal.code not in BOOTSTRAP_REFUSAL_CODES:
            raise
        confirmed_bootstrap_refusal(services, refusal)
        return {"name": "agent-adapter-name-collision", "status": "warn",
                "detail": "NOT-EVALUABLE: the daemon refused to list agents and adapters "
                          f"({refusal.code}); a daemon without an account (bootstrap) cannot",
                "action": {
                    "command": "mobe login",
                    "description": (
                        "The daemon for this home has no account yet, so it "
                        "cannot list agents or adapters and the collision "
                        "check was not run. Log in to bind the account, then "
                        "rerun doctor."
                    ),
                }}
    collisions = sorted(agent_names & adapter_names)
    if not collisions:
        return None
    first = collisions[0]
    return {
        "name": "agent-adapter-name-collision",
        "status": "warn",
        "detail": "Local agent and adapter share a name: " + ", ".join(collisions)
                  + f". Recreate each adapter as <name>{_RENAMED_SUFFIX}; doctor does not rename it.",
        "action": {
            "command": (
                f"mobe adapter add {first}{_RENAMED_SUFFIX} --app-id <app-id> "
                f"--secret-file <secret-file> --route <route> --default-route <route>; "
                f"mobe adapter remove {first} --force; mobe adapter reload"
            ),
            "description": (
                f"An agent and an adapter are both named {first}. First run "
                f"`mobe adapter status {first} --json` and note its App ID, "
                "routes and default route. Add the adapter again under "
                f"{first}{_RENAMED_SUFFIX} with those values, because "
                f"`mobe adapter remove {first}` deletes its credential file. "
                f"Then remove {first}, reload, and edit each agent cell that "
                "binds the old name with `mobe agent cell apply`. Doctor "
                "renames nothing itself."
            ),
        },
    }
