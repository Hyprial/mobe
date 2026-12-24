"""The records of a Cell that lie outside the agent home, as one file in the new home.

Landing must not make the agent known, and every function that writes these records
registers or publishes it. So they stay in the file until the step that registers the
agent reads them. Before that they are parsed by the types that own them.

The IDs in the records stay. Changed are the address of the agent, in the Cell document
wherever a whole string or a key equals it, the device, and paths below a folder that
moved.

A grant that names another agent, an entry of the user, a harness login or a folder
that does not move stays behind, and ``check`` names it. A grant that cannot be used is
named by its ID only, because the error can repeat its text.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mobe.core.runtime.ports.interface import MoveError, MovingCell, Problem
from mobe.kernel import parse_agent_uri

from ..codec import from_document, to_document
from ..kinds.agent.interface import Agent, CapabilityGrant, SecretGrant, SecretSource
from ..model import Cell, CellError
from .files import ARRIVED

if TYPE_CHECKING:
    from ..kinds.agent.interface import AgentRegistry

RECORDS = f"{ARRIVED}/cell.json"


def exported(cell: MovingCell, agent: Agent, document: Cell, registry: AgentRegistry, logins: Collection[str]) -> bytes:
    block = registry.agent_block(agent)
    return json.dumps({
        "agent": agent.to_json(),
        "cell": to_document(document),
        "capabilityGrants": [asdict(grant) for grant, reason in _capability_grants(cell, agent, registry) if reason is None],
        "keyGrants": [asdict(grant) for grant, reason in _key_grants(agent, registry, logins) if reason is None],
        "block": None if block is None else asdict(block),
        "sessionRefs": registry.session_ref_history(agent.actor, agent.entity_token),
    }).encode()


def notices(cell: MovingCell, agent: Agent, registry: AgentRegistry, logins: Collection[str]) -> list[Problem]:
    found = [f"Not carried: grant {grant.grant_id} ({grant.capability}): {reason}"
             for grant, reason in _capability_grants(cell, agent, registry) if reason]
    found += [f"Not carried: key grant {grant.grant_id}: {reason}" for grant, reason in _key_grants(agent, registry, logins) if reason]
    found += [f"Agent {grant.actor} uses a key of this agent and loses it: grant {grant.grant_id}"
              for grant in registry.secret_inventory() if grant.owner_entity_token == agent.entity_token and grant.actor != agent.actor]
    default = registry.default_claude_credential()
    if default is not None and default["ownerEntityToken"] == agent.entity_token:
        found.append("The default Claude login of this device belongs to this agent; the other agents here lose it")
    if agent.config is not None:
        paths = (agent.config.source, *dict(agent.config.shared_credentials).values())
        found += [f"Outside the agent home and not carried: {path}" for path in paths if not Path(path).is_relative_to(cell.home)]
    return [Problem(message, blocks=False) for message in found]


def _capability_grants(cell: MovingCell, agent: Agent, registry: AgentRegistry) -> list[tuple[CapabilityGrant, str | None]]:
    folders = (cell.home, agent.cwd, *(spec.cwd for spec in cell.members))

    def reason(grant: CapabilityGrant) -> str | None:
        if grant.capability in ("see-actors", "send-to"):
            others = [name for name in json.loads(grant.scope) if parse_agent_uri(name) and name != agent.uri]
            return f"it names {', '.join(others)}" if others else None
        if grant.capability == "shared-path":
            path = json.loads(grant.scope)["path"]
            return None if any(folder and Path(path).is_relative_to(folder) for folder in folders) else f"{path} stays on this device"
        return None

    return [(grant, reason(grant)) for grant in registry.capability_grants(agent.actor)]


def _key_grants(agent: Agent, registry: AgentRegistry, logins: Collection[str]) -> list[tuple[SecretGrant, str | None]]:
    def reason(grant: SecretGrant) -> str | None:
        if grant.source is SecretSource.USER_PROVIDER:
            return f"{grant.entry_id} is an entry of the user"
        if grant.source is SecretSource.AGENT_SHARED and grant.owner_entity_token != agent.entity_token:
            return f"{grant.entry_id} belongs to agent {grant.owner_actor}"
        return "it is for a harness login" if f"{grant.entry_id}/{grant.field_name or 'VALUE'}" in logins else None

    return [(grant, reason(grant)) for grant in registry.secret_inventory(agent.actor)]


def corrected(cell: MovingCell, body: bytes) -> bytes:
    """The records as they are true on the new device."""
    try:
        records = json.loads(body)
        agent, document = records["agent"], records["cell"]
        address = dict(cell.addresses)[agent["uri"]]
        if (agent["agentId"], document["cellId"]) != (cell.agent_id, cell.cell_id):
            raise MoveError("The records belong to another agent")
        device = parse_agent_uri(address)[1]
        if document["params"].get("agent.device") == agent["machine"]:
            document["params"]["agent.device"] = device
        agent |= {"uri": address, "machine": device}
        for key in ("cwd", "config", "harnessArgs"):
            agent[key] = _changed(agent[key], cell.new_argument)
        records["cell"] = _changed(document, lambda text: dict(cell.addresses).get(text, text))
        for grant in records["capabilityGrants"]:
            grant |= {"scope": _scope(cell, grant), "granted_by": dict(cell.addresses).get(grant["granted_by"], grant["granted_by"])}
        Agent.from_json(agent, "agent")
        from_document(records["cell"])
        for grant in records["capabilityGrants"]:
            _require(grant, lambda grant: CapabilityGrant(**grant))
        for grant in records["keyGrants"]:
            _require(grant, lambda grant: SecretGrant(**grant | {
                "source": SecretSource(grant["source"]), "environment_names": tuple(grant["environment_names"])}))
    except (ValueError, KeyError, TypeError, RuntimeError, CellError) as error:
        raise MoveError(f"The records of the Cell cannot be used here: {error}") from error
    return json.dumps(records).encode()


def _require(grant: dict[str, Any], make: Callable[[dict[str, Any]], object]) -> None:
    try:
        make(grant)
    except (ValueError, KeyError, TypeError):
        raise MoveError(f"grant {grant['grant_id']} is not valid") from None


def _scope(cell: MovingCell, grant: dict[str, Any]) -> str:
    if grant["capability"] == "shared-path":
        scope = json.loads(grant["scope"])
        return json.dumps(scope | {"path": cell.new_path(scope["path"]) or scope["path"]})
    if grant["capability"] in ("see-actors", "send-to"):
        return json.dumps([dict(cell.addresses).get(name, name) for name in json.loads(grant["scope"])])
    return grant["scope"]


def _changed(value: Any, change: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [_changed(item, change) for item in value]
    return {change(key): _changed(item, change) for key, item in value.items()} if isinstance(value, dict) else value
