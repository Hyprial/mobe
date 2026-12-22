"""Organization agent directory and its legacy per-device inventories.

A named entry identifies a worker inside one Agent. Its name supplies no
address. The Agent must still have an independently verified device and
all URI members must agree with its registered identity.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFs, OrgFsError
from mobe.core.domain.cells.kinds.org.membership.context import for_app
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.ipc import _invalid_device_diagnostics
from mobe.core.domain.cells.kinds.org.network.member_agents.exclusions import (
    OrgAgentExclusion as OrgAgentExclusion,
    OrgAgentExclusionStore as OrgAgentExclusionStore,
    derive_agent_org_labels as derive_agent_org_labels,
    exclusions_path as exclusions_path,
)
from mobe.identity import (
    PEOPLE_DIR,
    directory_device_path,
    directory_owner_principal,
    org_from_space_name,
    protected_directory_doc_id,
)
from mobe.kernel import (
    DaemonRequestError,
    canonical_agent_uri,
    canonical_user_uri,
    identity_slug,
    is_agent_id_segment,
    is_identity_id_segment,
    member_actor_parts,
    member_actor_uri,
    parse_agent_uri,
)

if TYPE_CHECKING:
    from mobe.core.domain.cells.interface import AgentCell, SpaceAgents


_ROW_KEYS = frozenset({"agentId", "agent", "name", "owner", "deviceId"})
_Device = tuple[str, str]
_Inventories = dict[_Device, list[dict[str, str]]]


def _bare(user: str) -> str:
    return directory_owner_principal(user).removeprefix("user:")


def _person_dir(owner: str) -> str:
    return f"{PEOPLE_DIR}/{identity_slug(_bare(owner))}"


def _path(owner: str, node_id: str) -> str:
    directory_device_path(owner, node_id)
    return f"{_person_dir(owner)}/agents-{node_id}.json"


def _rows(value: object, owner: str, node_id: str) -> list[dict[str, str]]:
    if not isinstance(value, list):
        raise ValueError("Agent inventory is not a list")
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != _ROW_KEYS:
            raise ValueError("Agent inventory row has the wrong fields")
        if not all(isinstance(field, str) and field for field in item.values()):
            raise ValueError("Agent inventory row has an invalid field")
        agent_id = item["agentId"]
        if not is_agent_id_segment(agent_id) or agent_id in seen:
            raise ValueError("Agent inventory row has a duplicate or invalid ID")
        if item["owner"] != canonical_user_uri(owner) or item["deviceId"] != node_id:
            raise ValueError("Agent inventory row names another owner or device")
        if parse_agent_uri(item["agent"]) != (owner, node_id, agent_id):
            raise ValueError("Agent inventory row has an invalid URI")
        seen.add(agent_id)
        rows.append(dict(item))
    return rows


class MemberAgentDirectory:
    def __init__(self, fs: OrgFs) -> None:
        self._fs = fs

    def publish(self, org: str, owner: str, node_id: str, agents: list[dict[str, str]]) -> bool:
        owner = _bare(owner)
        space = self._space(org)
        if owner not in self._members(space.space_id, space.owner):
            raise ValueError("publisher is not a current organization member")
        rows = _rows(agents, owner, node_id)
        path = _path(owner, node_id)
        payload = json.dumps(rows, sort_keys=True, separators=(",", ":"))
        try:
            current, _ = self._fs.read_text(space.space_id, path)
        except OrgFsError as error:
            if error.code != "unknown-doc":
                raise
        else:
            if current == payload:
                return False
        for parent in ("directory", "directory/people", path.rsplit("/", 1)[0]):
            try:
                self._fs.mkdir(space.space_id, parent)
            except OrgFsError as error:
                if error.code == "already-exists":
                    continue
                if error.code == "invalid-argument":
                    self._fs.listdir(space.space_id, parent)
                    continue
                raise
        self._fs.write_text(space.space_id, path, payload)
        return True

    def list(self, org: str) -> dict[str, object]:
        space = self._space(org)
        members = self._members(space.space_id, space.owner)
        inventories, partial = self._inventories(space, members, check_legacy_devices=True)
        rows, ambiguous = _unique_rows(row for rows in inventories.values() for row in rows)
        return {"org": org, "status": "partial" if partial or ambiguous else "ok", "agents": rows}

    def _inventories(
        self, space: Any, members: set[str], *, check_legacy_devices: bool = False
    ) -> tuple[_Inventories, bool]:
        inventories: _Inventories = {}
        partial = False
        for owner in sorted(members):
            parent = _person_dir(owner)
            try:
                files = self._fs.listdir(space.space_id, parent)
            except OrgFsError as error:
                if error.code == "unknown-doc":
                    partial = True
                    continue
                raise
            files_found = [
                node for node in files
                if node.name.startswith("agents-") and node.name.endswith(".json")
            ]
            if not files_found:
                partial = True
            if check_legacy_devices and self._missing_inventories(space.space_id, owner, files_found):
                partial = True
            for node in files_found:
                path = f"{parent}/{node.name}"
                node_id = node.name[len("agents-"):-len(".json")]
                try:
                    if node.kind != "doc" or node.doc_id != protected_directory_doc_id(
                        space.space_id, path, space_owner=space.owner
                    ):
                        raise ValueError("inventory document identity is invalid")
                    authors = {
                        _bare(author)
                        for author in self._fs.document_authors(
                            space.space_id, f"id:{node.node_id}"
                        )
                    }
                    if authors != {owner}:
                        raise ValueError("inventory document author is invalid")
                    content, _ = self._fs.read_text(space.space_id, f"id:{node.node_id}")
                    rows = _rows(json.loads(content), owner, node_id)
                except (OrgFsError, TypeError, ValueError, KeyError):
                    partial = True
                    continue
                inventories.setdefault((owner, node_id), []).extend(rows)
        return inventories, partial

    def _missing_inventories(self, space_id: str, owner: str, files: Iterable[Any]) -> bool:
        try:
            devices = self._fs.listdir(space_id, f"directory/devices/{owner}")
        except OrgFsError as error:
            if error.code != "unknown-doc":
                raise
            return False
        expected = {node.name for node in devices if node.kind == "doc" and node.name.endswith(".json")}
        return bool(expected - {node.name.removeprefix("agents-") for node in files})

    def _space(self, org: str) -> Any:
        matches = [space for space in self._fs.spaces() if org_from_space_name(space.name, space_id=space.space_id) == org]
        if len(matches) != 1:
            raise OrgFsError("unknown-space" if not matches else "ambiguous-space", {"org": org})
        return matches[0]

    def _members(self, space_id: str, space_owner: str) -> set[str]:
        return {_bare(space_owner), *(_bare(member.user) for member in self._fs.members(space_id))}


def publish_for_app(app: Any, orgs: list[str]) -> dict[str, object]:
    fs = app._require_orgfs_runtime().facade
    owner = _bare(str(app.owner))
    node_id = str(app.node_id)
    rows = [
        {
            "agentId": agent.agent_id,
            "agent": agent.uri,
            "name": agent.actor,
            "owner": canonical_user_uri(owner),
            "deviceId": node_id,
        }
        for agent in app.agents.list()
        if _bare(str(agent.owner)) == owner and agent.machine == node_id
    ]
    directory = MemberAgentDirectory(fs)
    home = getattr(app, "mobe_home", None)
    exclusions = OrgAgentExclusionStore(Path(home)) if home else None
    published: list[str] = []
    errors: list[dict[str, str]] = []
    for org in orgs:
        try:
            org_rows = rows
            if exclusions is not None:
                space = directory._space(org)
                excluded = exclusions.excluded_agent_ids(space.space_id)
                if excluded:
                    org_rows = [row for row in rows if row["agentId"] not in excluded]
            if directory.publish(org, owner, node_id, org_rows):
                published.append(org)
        except (OrgFsError, ValueError) as error:
            errors.append({"org": org, "code": getattr(error, "code", "INVALID_INVENTORY")})
    return {"published": published, "errors": errors}


def devices_for_app(app: Any, org: str):
    fs = app._require_orgfs_runtime().facade
    return OrgFsDirectoryStore(fs, invalid_devices=_invalid_device_diagnostics(app)).list_devices(org)


def _unique_rows(rows: Iterable[dict[str, str]]) -> tuple[list[dict[str, str]], set[str]]:
    by_id: dict[str, dict[str, str]] = {}
    ambiguous: set[str] = set()
    for row in rows:
        agent_id = row["agentId"]
        if by_id.setdefault(agent_id, row) != row:
            ambiguous.add(agent_id)
    return [by_id[key] for key in sorted(by_id.keys() - ambiguous)], ambiguous


def named_harness_entry(entry: AgentCell) -> str | None:
    """Recognize only the one declared entry alongside any canonical URI members."""
    from mobe.core.domain.cells.structure import parse_structure

    structure = parse_structure(entry.cell)
    name = structure.entry
    if (not name or structure.problems or not name.isprintable() or name.strip() != name
            or ":" in name or "@" in name or is_identity_id_segment(name)):
        return None
    if "cell.entry" not in entry.cell.params and name not in entry.cell.param("cell.members", {}):
        return None
    names = [member.name for member in structure.harness_members if parse_agent_uri(member.name) is None]
    if names != [name] or member_actor_parts(member_actor_uri(entry.agent_id, name)) != (entry.agent_id, name):
        return None
    return name


def _cell_device(entry: AgentCell, owner: str, legacy_devices: set[str], snapshot: SpaceAgents) -> str | None:
    harnesses = [parse_agent_uri(member.ref) for member in entry.cell.members if member.role == "harness"]
    if None in harnesses:
        if (snapshot.binding.state != "verified" or snapshot.binding.writer_of(entry.cell.authority) != entry.writer
                or snapshot.incomplete_for({entry.writer}) or entry.agent_id in snapshot.ambiguous
                or named_harness_entry(entry) is None):
            return None
        harnesses = [address for address in harnesses if address is not None]
    device = entry.cell.param("agent.device")
    if "agent.device" not in entry.cell.params:
        if harnesses:
            address = harnesses[0]
            device = None if address is None else address[1]
        elif len(legacy_devices) == 1:
            device = next(iter(legacy_devices))
    if not isinstance(device, str) or not device or ":" in device or device.strip() != device:
        return None
    if any(address != (owner, device, entry.agent_id) for address in harnesses):
        return None
    return device


def _rows_from_cells(
    snapshot: SpaceAgents, members: set[str], devices: set[_Device], inventories: _Inventories
) -> tuple[list[dict[str, str]], bool]:
    cells = [(owner, entry) for entry in snapshot.cells if (owner := _bare(entry.writer)) in members]
    active_ids = Counter(entry.agent_id for _, entry in cells if not entry.cell.retired)
    bound = {_bare(writer) for writer in snapshot.binding.writers.values()}
    partial = (
        snapshot.binding.state != "verified" or bool(members - bound)
        or snapshot.incomplete_for({canonical_user_uri(member) for member in members})
        or any(active_ids[agent_id] > 1 for agent_id in snapshot.ambiguous)
    )
    legacy_devices: dict[tuple[str, str], set[str]] = {}
    for (owner, device), rows in inventories.items():
        for row in rows:
            legacy_devices.setdefault((owner, row["agentId"]), set()).add(device)

    seen_devices: set[_Device] = set()
    atomic_devices: set[_Device] = set()
    retired: set[tuple[str, str]] = set()
    targets: list[dict[str, str]] = []
    for owner, entry in cells:
        agent_id = entry.agent_id
        if entry.cell.retired:
            retired.add((owner, agent_id))
        listed_on = legacy_devices.get((owner, agent_id), set())
        device = _cell_device(entry, owner, listed_on, snapshot)
        if device is None or (owner, device) not in devices:
            partial |= not entry.cell.retired
            continue
        key = (owner, device)
        seen_devices.add(key)
        if entry.atomic_json:
            atomic_devices.add(key)
        if entry.cell.retired or active_ids[agent_id] > 1:
            continue
        if not entry.atomic_json and device not in listed_on:
            partial |= key not in inventories
            continue
        targets.append({
            "agentId": agent_id, "agent": canonical_agent_uri(owner, device, agent_id),
            "name": entry.cell.name, "owner": entry.writer, "deviceId": device,
        })

    fallback, duplicate = _unique_rows(
        row for (owner, device), rows in inventories.items()
        if (owner, device) not in atomic_devices
        for row in rows
        if row["agentId"] not in active_ids and (owner, row["agentId"]) not in retired
    )
    return targets + fallback, partial or bool(devices - seen_devices or fallback or duplicate)


def chat_directory_for_app(app: Any) -> dict[str, object]:
    """Project organization targets from the latest scan and current directory records."""

    owner_value = getattr(app, "owner", None)
    if not isinstance(owner_value, str) or not owner_value:
        return {"targets": [], "orgDirectoryStatus": {}}
    try:
        runtime = app._require_orgfs_runtime()
        fs = runtime.facade
        active = for_app(app, repair_current=False).active
    except (DaemonRequestError, OrgFsError, RuntimeError):
        return {"targets": [], "orgDirectoryStatus": {}}
    directory = MemberAgentDirectory(fs)
    cell_runtime = getattr(app, "current_cell_runtime", lambda: None)()
    read_cells = getattr(cell_runtime, "org_agents", lambda _space: None)
    owner = _bare(owner_value)
    by_uri: dict[str, dict[str, object]] = {}
    status: dict[str, str] = {}
    for org in sorted(active):
        try:
            space = directory._space(org)
            members = directory._members(space.space_id, space.owner)
            if owner not in members:
                continue
            snapshot = read_cells(space.space_id)
            if snapshot is not None and snapshot.failed:
                status[org] = "unavailable"
                continue
            live_devices = {
                (device_owner, device.device_id) for device in devices_for_app(app, org)
                if (device_owner := _bare(device.owner)) in members
            }
            inventories, _ = directory._inventories(space, members)
        except (OrgFsError, RuntimeError, ValueError):
            status[org] = "unavailable"
            continue
        if snapshot is None:
            agents, _ = _unique_rows(row for rows in inventories.values() for row in rows)
            partial = True
        else:
            agents, partial = _rows_from_cells(snapshot, members, live_devices, inventories)
        if not partial and len(members) > 1 and callable(getattr(runtime, "status", None)):
            try:
                online = runtime.status(space.space_id).holders_online
                partial = not any(holder != runtime.node_id for holder in online)
            except (OrgFsError, RuntimeError):
                partial = True
        status[org] = "partial" if partial else "ok"
        for agent in agents:
            if (_bare(agent["owner"]), agent["deviceId"]) not in live_devices:
                status[org] = "partial"
                continue
            uri = agent["agent"]
            row = by_uri.setdefault(uri, {
                "targetKind": "agent",
                "targetUri": uri,
                "actor": uri,
                "status": "unknown",
                "deliverable": True,
                "agentId": agent["agentId"],
                "displayName": agent["name"],
                "orgs": [],
            })
            row["orgs"].append(org)
    return {"targets": [by_uri[uri] for uri in sorted(by_uri)], "orgDirectoryStatus": status}
