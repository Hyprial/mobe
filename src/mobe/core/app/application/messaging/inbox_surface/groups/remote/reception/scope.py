"""Read the creator's setting against the live, registered Agent and the exact organization seat.

The setting is an ordered root entry. Its id fences edits and pending offers.
The generation of the entry worker is a separate constraint on each exchange.
Configuration can choose a live peer of the same creator seat. Each request
must independently verify its own sender.
"""

from dataclasses import dataclass

from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.domain.cells.kinds.org.interface import read_org_name
from mobe.core.domain.cells.kinds.org.network.member_agents import named_harness_entry
from mobe.core.domain.messaging.interface import (
    EVENT_RECEPTION, GroupLog, ReceptionSetting, SystemEvent, reception_setting,
)
from mobe.core.runtime.ports import StorageError
from mobe.kernel import DaemonRequestError, canonical_user_uri, is_user_id_segment, member_actor_parts, parse_agent_uri

from ... import requests
from .. import seats


@dataclass(frozen=True, slots=True)
class Target:
    root: str
    title: str
    version: str
    join: str
    session: str
    org_name: str | None


def current(read):
    return reception_setting(read)


def live_entry(app, address):
    agent = app.agents.get(address)
    registry = getattr(app, "_cell_actor_registry", None)
    if not registry or not agent or not agent.cell_id or agent.uri != address:
        return None
    snapshot = registry.snapshot(agent.cell_id)
    entry = app._harness_entry_member(agent)
    if not entry or not snapshot or entry != snapshot.entry_member or snapshot.source_stale:
        return None
    with app._worker_status_snapshot():
        worker = address
        if entry != address:
            keys = app._harness_consumer_read_keys(agent.actor)
            if len(keys) != 2 or keys[0] != address:
                return None
            worker = keys[1]
            parsed = parse_agent_uri(worker)
            if not parsed or member_actor_parts(parsed[2]) != (agent.actor, entry):
                return None
        try:
            bound = app._entry_reply_scope(worker)
        except DaemonRequestError:
            return None
        if not bound or bound[:2] != (address, agent.cell_id) or app._managed_worker_running(worker) is not True:
            return None
        session = app._worker_session_ref(worker)
    if not session or registry.snapshot(agent.cell_id) != snapshot:
        return None
    return worker, seats._digest([entry, worker, agent.cell_id, snapshot.epoch, snapshot.effective_revision, session])


def online(app, address):
    active = live_entry(app, address)
    return active[1] if active else None


def _org_name(app, route):
    fs = app._require_orgfs_runtime().facade
    name = read_org_name(fs, route.view["spaceId"])
    if name and (not name.isprintable() or len(name) > 200):
        raise PermissionError
    return name or None


def _authority(route):
    return seats._digest([seats.scope(route), route.local["uid"], route.local["deviceId"], route.local["addedAt"]])


def _owner(app, read, manager):
    owner = read.state.member(manager)
    if (manager != canonical_user_uri(app.owner) or manager != read.state.created_by
            or read.root_writer != app.node_id or not owner or not owner.manager):
        raise PermissionError


def _publisher(app, view, device, address, *, incoming):
    """Verify the unique Agent document and bind any named entry to its owner."""
    if not view or view.failed or view.binding.state != "verified":
        return False
    writer = canonical_user_uri(device["owner"])
    uid = canonical_user_uri(device["uid"])
    if view.binding.writer_of(uid) != writer or view.incomplete_for({writer}):
        return False
    agent_id = parse_agent_uri(address)[2]
    matches = [row for row in view.cells if row.agent_id == agent_id and not row.cell.retired]
    if len(matches) != 1 or agent_id in view.ambiguous:
        return False
    row, = matches
    if row.writer != writer or row.cell.authority != uid:
        return False
    harnesses = {member.ref for member in row.cell.members if member.role == "harness"}
    if harnesses - {address}:
        if any(parse_agent_uri(ref) and ref != address for ref in harnesses):
            return False
        name = named_harness_entry(row)
        if not name or harnesses - {address} != {name}:
            return False
        if not incoming and app._harness_entry_member(app.agents.get(address)) != name:
            return False
        return row.cell.params.get("agent.device", device["deviceId"]) == device["deviceId"]
    if "agent.device" in row.cell.params:
        return row.cell.params["agent.device"] == device["deviceId"] and harnesses <= {address}
    return harnesses == {address}


def _online_holders(app, space):
    try:
        return frozenset(app._require_orgfs_runtime().status(space).holders_online)
    except (StorageError, DaemonRequestError, OSError, RuntimeError):
        return frozenset()


def published(app, route, address, *, incoming):
    """A complete roster and the exact authority device are required on both ends.

    A new member's own Agent documents may not yet be indexed. Check the intended
    publisher against one stable scan, never a name or a legacy inventory alone.
    """
    space = route.view["spaceId"]
    cells = getattr(app, "current_cell_runtime", lambda: None)()
    view = cells.org_agents(space) if cells else None
    directory = app._published_chat_directory()
    if not peer._published(app, route, address, incoming=incoming, targets=directory["targets"]):
        return False
    status = directory["orgDirectoryStatus"].get(route.org)
    if status == "ok" and cells is None:
        return True
    device = route.peer if incoming else route.local
    if status not in ("ok", "partial") or not _publisher(app, view, device, address, incoming=incoming):
        return False
    return (status == "ok" or route.peer["deviceId"] in _online_holders(app, space)) and cells.org_agents(space) == view


def _verify(app, route, address):
    if (route.local["owner"] != app.owner or route.local["deviceId"] != app.node_id
            or route.local["uid"] == route.peer["uid"] or route.peer["owner"] == app.owner
            or route.peer["deviceId"] == app.node_id or not is_user_id_segment(route.peer["uid"])
            or route.view.get("authorityDeviceId") != app.node_id or not seats.owns(app, route, app.owner)
            or not published(app, route, address, incoming=False)):
        raise PermissionError
    session = online(app, address)
    if not session:
        raise PermissionError
    return session


def _eligible(read, route, address):
    if not seats.authority_matches(read, route) or any(
        row.system and row.system.scope not in (None, seats.scope(route)) for row in read.entries
    ):
        raise PermissionError
    actor = parse_agent_uri(address)[2]
    member = read.state.member(actor)
    join = dict(read.state.join_ids).get(actor)
    if not member or member.kind != "agent" or member.address != address or not join:
        raise PermissionError
    return actor, join


def configure(app, log, root, manager, *, version, org, recipient):
    from ..authority import _store

    read, _ = requests._existing_read(log, root, complete=True)
    _owner(app, read, manager)
    if current(read)[0] != version:
        raise PermissionError
    if org is None and recipient is None:
        target = manager
        setting = ReceptionSetting(version)
    else:
        routes = [route for route in seats.routes_for(app) if route.org == org]
        if not recipient or not org or len({_authority(route) for route in routes}) != 1:
            raise PermissionError
        route = routes[0]
        if len(routes) > 1:
            online = _online_holders(app, route.view["spaceId"])
            route = next((r for r in routes if r.peer["deviceId"] in online), route)
        _verify(app, route, recipient)
        target, join = _eligible(read, route, recipient)
        setting = ReceptionSetting(version, org, recipient, join, _authority(route))
    key = requests._entry_id("group-reception", root, version, seats._digest(setting.to_json()))
    change = SystemEvent(EVENT_RECEPTION, target, reception=setting)
    entry = requests._system(app.node_id, root, key, manager, requests._stamp(read.entries), change)
    try:
        with _store(app):
            after = requests._write_read(log, root, [entry], complete=True)
    except GroupLog.MembershipChanged:
        raise PermissionError from None
    if current(after) != (key, setting if recipient else None):
        raise PermissionError
    return key


def manage(app, exchange, params, manager):
    root = params["conversationId"]
    log = exchange.local()
    if params["action"] == "setReception":
        org, recipient = params.get("org"), params.get("recipient")
        version = configure(app, log, root, manager, version=params["receptionVersion"], org=org, recipient=recipient)
    else:
        read, _ = requests._existing_read(log, root, complete=True)
        _owner(app, read, manager)
        version, choice = current(read)
        org, recipient = (choice.org, choice.address) if choice else (None, None)
    return {"ok": True, "items": [], "reception": {"version": version, "org": org, "recipient": recipient}}


def publication(app, log, route, address):
    """Answer a single verified peer without listing or naming any root."""
    session = _verify(app, route, address)
    roots = log.groups()
    if len(roots) > 512:
        raise PermissionError
    versions = []
    for root in roots:
        read = log.read_status(root)
        if read.pending:
            raise PermissionError
        version, choice = current(read)
        if not choice or (choice.address, choice.org) != (address, route.org):
            continue
        if read.group_id or choice.authority != _authority(route):
            continue
        _owner(app, read, canonical_user_uri(app.owner))
        _, join = _eligible(read, route, address)
        versions.append((version, join))
    if not versions:
        raise PermissionError
    return seats._digest([route.pin, seats.binding(route), session, address, _org_name(app, route), sorted(versions)])


def resolve(app, log, route, address, title):
    session = _verify(app, route, address)
    roots = log.groups()
    if len(roots) > 512:
        raise PermissionError
    match = None
    for root in roots:
        read = log.read_status(root)
        if read.pending:
            raise PermissionError
        if read.state.title != title:
            continue
        if match or read.group_id or read.state.member(canonical_user_uri(route.peer["owner"])):
            raise PermissionError
        _owner(app, read, canonical_user_uri(app.owner))
        version, choice = current(read)
        if (not choice or choice.address != address or choice.org != route.org
                or choice.authority != _authority(route)):
            raise PermissionError
        _, join = _eligible(read, route, address)
        match = Target(root, title, version, join, session, _org_name(app, route))
    if not match:
        raise PermissionError
    return match
