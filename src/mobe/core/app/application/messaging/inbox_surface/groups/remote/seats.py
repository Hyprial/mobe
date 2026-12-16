"""Resolve a scoped group address against live, authenticated organization devices."""

from __future__ import annotations

import hashlib
import json
from urllib.parse import unquote

from mobe.core.app.application.messaging.direct_users.peer import Route, routes_for
from mobe.core.domain.cells.kinds.org.network.member_agents import chat_targets_for_app
from mobe.core.domain.cells.user_agent.naming import is_user_agent_address
from mobe.core.domain.messaging.conversations.groups import MEMBER_AGENT, MEMBER_USER
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, parse_agent_uri, parse_user_uri

from ..members import Candidate


def _digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def scope(route: Route) -> str:
    return _digest([route.org, route.view["spaceId"], route.view["tailnetId"]])


def binding(route: Route) -> str:
    """Keep a membership stable across roster refreshes but not removal and readmission."""
    identities = sorted([row["uid"], row["owner"], row["addedAt"]] for row in (route.local, route.peer))
    return _digest([scope(route), identities])


def _refuse():
    return DaemonRequestError(ipc_errors.UNSUPPORTED_TARGET, "no verified organization member for this group")


def resolve(app, reference: str):
    _, encoded, uri = reference.split("/", 2) if reference.count("/") >= 2 else ("", "", "")
    org = unquote(encoded)
    agent = parse_agent_uri(uri)
    owner = agent[0] if agent else parse_user_uri(uri)
    if not org or not owner or owner == app.owner or is_user_agent_address(uri):
        raise _refuse()
    matches = [
        route for route in routes_for(app)
        if route.org == org and route.local.get("owner") == app.owner
        and route.local["deviceId"] == app.node_id and route.peer.get("owner") == owner
        and (not agent or agent[1] == route.peer["deviceId"])
    ]
    if len({binding(route) for route in matches}) != 1:
        raise _refuse()
    route = matches[0]
    if not agent:
        if uri != canonical_user_uri(owner):
            raise _refuse()
        return Candidate(uri, MEMBER_USER, owner), route
    rows = [
        row for row in chat_targets_for_app(app)
        if row["targetUri"] == uri and row["agentId"] == agent[2] and org in row["orgs"]
        and row["deliverable"] is True
    ]
    if len(rows) != 1:
        raise _refuse()
    return Candidate(agent[2], MEMBER_AGENT, rows[0]["displayName"], uri), route
