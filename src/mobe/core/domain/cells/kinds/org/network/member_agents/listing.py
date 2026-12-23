"""Local Agent visibility in joined organizations."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mobe.core.domain.cells.kinds.org.membership.context import for_app
from mobe.core.domain.cells.kinds.org.network.ipc import _org_actors
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.runtime.ports import StorageError
from mobe.identity import AgentError
from mobe.kernel import DaemonRequestError, ipc_errors, parse_agent_uri

from . import _chat_directory_for_listing as chat_directory_for_app
from .exclusions import OrgAgentExclusionStore


def _directory_unavailable() -> DaemonRequestError:
    return DaemonRequestError(
        ipc_errors.SERVICE_UNAVAILABLE, "The Agent directory is unavailable. Try again.", {"retryable": True},
    )


def _local_agent(app: Any, name: str) -> Any:
    agent = app.agents.get(name)
    if agent is not None and (agent.owner, agent.machine) == (app.owner, app.node_id):
        return agent

    try:
        directory = chat_directory_for_app(app)
    except (DaemonRequestError, StorageError, RuntimeError, OSError, ValueError) as error:
        raise _directory_unavailable() from error

    devices: set[str] = set()
    for row in directory["targets"]:
        uri = row["targetUri"]
        address = parse_agent_uri(uri)
        if address is None:
            continue
        owner, device, _ = address
        if owner == app.owner and device != app.node_id and name in (uri, row["agentId"], row["displayName"]):
            devices.add(device)
    if not devices:
        if "unavailable" in directory.get("orgDirectoryStatus", {}).values():
            raise _directory_unavailable()
        raise DaemonRequestError(ipc_errors.AGENT_NOT_FOUND, f"Agent {name!r} was not found.")
    if len(devices) == 1:
        device_id = next(iter(devices))
        raise DaemonRequestError(
            ipc_errors.AGENT_NOT_ON_THIS_DEVICE,
            f"Agent {name!r} is on device {device_id!r}. Run this command on that device.",
            {"deviceId": device_id},
        )
    raise DaemonRequestError(
        ipc_errors.AGENT_NOT_ON_THIS_DEVICE,
        f"Agent {name!r} is on another device. Run this command on its device.",
    )


def _org_label(org: dict[str, Any]) -> str:
    return org.get("name") or org["org"]


def _select(rows: list[dict[str, Any]], selector: str) -> dict[str, Any]:
    by_space_id = next((row for row in rows if row["spaceId"] == selector), None)
    if by_space_id is not None:
        return by_space_id
    matches = [row for row in rows if _org_label(row) == selector]
    if len(matches) > 1:
        candidates = sorted(row["spaceId"] for row in matches)
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"Organization name {selector!r} is ambiguous. Select a spaceId: {', '.join(candidates)}.",
            {"candidates": candidates},
        )
    if not matches:
        raise DaemonRequestError(ipc_errors.ORG_SPACE_NOT_JOINED, "Organization membership is not active.")
    return matches[0]


def _row(org: dict[str, Any], listed: bool) -> dict[str, Any]:
    return {"org": _org_label(org), "spaceId": org["spaceId"], "listed": listed}


def agent_org_listing(app: Any, params: Mapping[str, Any], *, listed: bool | None) -> dict[str, Any]:
    """Return or persist listing preferences using the local organization actors."""
    name = params["name"].strip()
    selector = params.get("org", "").strip()
    if not name or (listed is not None and not selector):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Agent and organization selectors must not be blank.")
    try:
        agent = _local_agent(app, name)
    except AgentError as error:
        raise DaemonRequestError(AgentError.code, str(error)) from error

    store = OrgAgentExclusionStore(Path(app.mobe_home))
    try:
        if store.carried(agent.actor):
            raise OrgNetworkError(ipc_errors.SERVICE_UNAVAILABLE, "Carried Agent settings are awaiting adoption.")
        active = for_app(app, repair_current=False).active
        rows = [row for row in active.values() if row.get("role") is not None]
        rows.sort(key=lambda row: (_org_label(row), row["spaceId"]))
        if listed is None:
            return {"agentId": agent.agent_id, "orgs": _read(app, rows, store, agent.agent_id)}
        org = _select(rows, selector)
        with _org_actors(app).use_org(org["org"]) as actor:
            change = actor.include_agent if listed else actor.exclude_agent
            result = change(agent.agent_id, expected_space_id=org["spaceId"], actor=agent.actor)
        return {"agentId": agent.agent_id, **_row(org, listed), "changed": result["changed"]}
    except OrgNetworkError as error:
        if error.code == ipc_errors.ORG_SPACE_NOT_JOINED:
            raise DaemonRequestError(error.code, str(error)) from error
        if error.code == ipc_errors.ORG_ACTOR_TIMEOUT:
            raise DaemonRequestError(error.code, str(error)) from error
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, str(error), {"retryable": True}) from error
    except (OSError, ValueError) as error:
        raise DaemonRequestError(
            ipc_errors.SERVICE_UNAVAILABLE,
            "Agent organization settings are unavailable. Retry when the settings can be read and saved.",
            {"retryable": True},
        ) from error
    except DaemonRequestError as error:
        if error.code in (ipc_errors.INVALID_ARGUMENT, ipc_errors.ORG_SPACE_NOT_JOINED):
            raise
        raise DaemonRequestError(
            ipc_errors.SERVICE_UNAVAILABLE, "Organization membership is unavailable. Try again.", {"retryable": True},
        ) from error


def _read(app: Any, rows: list[dict[str, Any]], store: OrgAgentExclusionStore, agent_id: str) -> list[dict[str, Any]]:
    if not rows:
        store.list()
        return []
    actors = _org_actors(app)
    result = []
    for org in rows:
        with actors.use_org(org["org"]) as actor:
            excluded = actor.agent_exclusions(expected_space_id=org["spaceId"])
        result.append(_row(org, agent_id not in excluded))
    return result
