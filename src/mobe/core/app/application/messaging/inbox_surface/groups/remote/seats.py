"""Resolve a scoped group address against live, authenticated organization devices."""

from __future__ import annotations

import hashlib
import json
from urllib.parse import unquote

from mobe.core.app.application.messaging.direct_users.peer import Route, local_rosters, routes_for
from mobe.core.domain.messaging.interface import GroupRead, MEMBER_AGENT, MEMBER_USER
from mobe.core.runtime.ports import StorageError
from mobe.kernel import (
    DaemonRequestError, canonical_user_uri, ipc_errors, is_agent_id_segment, parse_agent_uri, parse_user_uri,
)

from ..members import Candidate


def chat_targets_for_app(app):
    return app.list_message_targets({"kind": "agent"})["targets"]


def _digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def scope(route: Route) -> str:
    return _scope(route.org, route.view)


def _scope(org, view) -> str:
    return _digest([org, view["spaceId"], view["tailnetId"]])


def binding(route: Route) -> str:
    """Keep a membership stable across roster refreshes but not removal and readmission."""
    identities = sorted([row["uid"], row["owner"], row["addedAt"]] for row in (route.local, route.peer))
    return _digest([scope(route), identities])


def _refuse():
    return DaemonRequestError(
        ipc_errors.UNSUPPORTED_TARGET,
        "No verified organization member for this group. Check the group creator's authority device, "
        "the selected organization and the verified roster. Use org/<encoded-org>/user:<account> "
        "or org/<encoded-org>/<full-agent-URI>.",
    )


def owns(app, route: Route, owner: str) -> bool:
    return _owns_space(app, route.view["spaceId"], owner)


def _owns_space(app, space_id: str, owner: str) -> bool:
    try:
        fs = app._require_orgfs_runtime().facade
        return any(row.space_id == space_id and row.owner == canonical_user_uri(owner)
                   for row in fs.spaces())
    except (StorageError, DaemonRequestError, OSError):
        return False


def can_manage(app, read: GroupRead) -> bool:
    """Only the root writer can act, even if the last guest has left the organization."""
    pinned = read.member_scope
    return pinned is None or authority_space(app, read, pinned) is not None


def authority_space(app, read: GroupRead, pinned: str) -> tuple[str, str] | None:
    """Resolve the root's admission against the current, verified directory."""
    matches = {
        (org, view["spaceId"]) for org, view, local, _ in local_rosters(app)
        if _scope(org, view) == pinned and local.get("owner") == app.owner
        and read.state.created_by == canonical_user_uri(app.owner)
        and read.root_writer == app.node_id == local.get("deviceId") == view.get("authorityDeviceId")
        and _owns_space(app, view["spaceId"], app.owner)
    }
    return matches.pop() if len(matches) == 1 else None


def publication_source(app, read: GroupRead, document_org: str | None) -> tuple[str, str] | None:
    """Identify the organization and the admission that each recap must attest to."""
    root = GroupRead(read.root_entries, read.pending, state=read.state) if read.group_id else read
    pinned = root.member_scope
    first = root.first_admission
    if not pinned or not first or first.writer != root.root_writer or first.sender != root.state.created_by:
        return None
    source = authority_space(app, root, pinned)
    if source is None:
        return None
    org, space_id = source
    directory = app._conversation_placement.org_spaces().get(org)
    if directory is None or directory.space_id != space_id or document_org not in (None, org):
        return None
    return org, first.entry_id


def authority_matches(read: GroupRead, route: Route, *, receiving: bool = False) -> bool:
    source = route.peer if receiving else route.local
    return (
        read.state.created_by == canonical_user_uri(source["owner"])
        and read.root_writer == source["deviceId"] == route.view.get("authorityDeviceId")
    )


def resolve(app, reference: str, read: GroupRead):
    _, encoded, uri = reference.split("/", 2) if reference.count("/") >= 2 else ("", "", "")
    org = unquote(encoded)
    agent = parse_agent_uri(uri)
    owner = agent[0] if agent else parse_user_uri(uri)
    if not org or not owner or owner == app.owner or (agent and not is_agent_id_segment(agent[2])):
        raise _refuse()
    matches = [
        route for route in routes_for(app)
        if route.org == org and route.local.get("owner") == app.owner
        and route.local["deviceId"] == app.node_id and route.peer.get("owner") == owner
        and (not agent or agent[1] == route.peer["deviceId"])
        and authority_matches(read, route) and owns(app, route, app.owner)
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
        if row.get("targetUri") == uri and row.get("agentId") == agent[2] and org in row.get("orgs", ())
        and row["deliverable"] is True
    ]
    if len(rows) != 1:
        raise _refuse()
    return Candidate(agent[2], MEMBER_AGENT, rows[0]["displayName"], uri), route
