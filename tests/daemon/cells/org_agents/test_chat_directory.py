"""The organization chat directory reads verified agent cells (#1686)."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.direct_users.peer import _published
from mobe.core.domain.cells.kinds.org.network import member_agents
from mobe.core.domain.cells.org_agents import AgentCell, SpaceAgents, SpaceBinding
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from tests.daemon.cells.org_agents.test_agent_view import agent, mint_agent_id
from tests.daemon.cells.org_agents.test_space_bindings import BOB, EVE
from tests.daemon.org_membership.reads.test_member_directory import DirectoryFacade
from tests.daemon.orgfs.coordinator.support import OWNER

ORG = "group-team"
OWNER_NAME = OWNER.removeprefix("user:")
BOB_NAME = BOB.removeprefix("user:")


class Directory:
    def __init__(self, monkeypatch):
        self.fs = DirectoryFacade(owner=OWNER_NAME, active_users={BOB_NAME})
        self.fs.create_space(ORG)
        self.store = member_agents.MemberAgentDirectory(self.fs)
        self.devices = [SimpleNamespace(owner=BOB_NAME, device_id="mac")]
        self.online = ("local", "remote")
        self.binding = SpaceBinding({"owner": OWNER, "bob": BOB}, "verified")
        self.snapshot = SpaceAgents(binding=self.binding)
        self.runtime = SimpleNamespace(
            facade=self.fs, node_id="local",
            status=lambda _space: SimpleNamespace(holders_online=self.online),
        )
        self.cell_runtime = SimpleNamespace(org_agents=lambda _space: self.snapshot)
        self.app = SimpleNamespace(
            owner=OWNER_NAME,
            _require_orgfs_runtime=lambda: self.runtime,
            current_cell_runtime=lambda: self.cell_runtime,
            _published_chat_directory=self.read,
        )
        monkeypatch.setattr(member_agents, "for_app", lambda _app, repair_current: SimpleNamespace(active={ORG: {}}))
        monkeypatch.setattr(member_agents, "devices_for_app", lambda _app, _org: self.devices)

    def publish(self, agent_ids, *, owner=BOB_NAME, device="mac"):
        self.fs.owner = owner
        try:
            self.store.publish(ORG, owner, device, [{
                "agentId": agent_id, "agent": f"agent:{owner}:{device}:{agent_id}",
                "owner": f"user:{owner}", "deviceId": device, "name": "old name",
            } for agent_id in agent_ids])
        finally:
            self.fs.owner = OWNER_NAME

    def read(self):
        return member_agents.chat_directory_for_app(self.app)

    def result(self):
        result = self.read()
        return {row["agentId"]: row["displayName"] for row in result["targets"]}, result["orgDirectoryStatus"][ORG]

    def peer_admits(self, agent_id):
        route = SimpleNamespace(org=ORG, peer={"owner": BOB_NAME, "deviceId": "mac"})
        return _published(self.app, route, f"agent:{BOB_NAME}:mac:{agent_id}", incoming=True)


def cell_row(agent_id, *, atomic=False, writer=BOB, **changes):
    return AgentCell(agent_id, writer, agent(agent_id, writer, **changes), atomic)


@pytest.fixture
def directory(monkeypatch):
    return Directory(monkeypatch)


@pytest.mark.parametrize(("format_", "legacy", "listed", "state"), [
    ("retired", "present", False, "ok"),
    ("atomic", "missing", True, "ok"),
    ("text", "present", True, "ok"),
    ("text", "empty", False, "ok"),
    ("text", "missing", False, "partial"),
    ("absent", "present", True, "partial"),
])
def test_version_n_agent_table(directory, format_, legacy, listed, state):
    agent_id = mint_agent_id()
    if format_ != "absent":
        row = cell_row(agent_id, atomic=format_ == "atomic", retired=format_ == "retired")
        directory.snapshot = replace(directory.snapshot, cells=(row,))
    if legacy != "missing":
        directory.publish([agent_id] if legacy == "present" else [])
    name = "old name" if format_ == "absent" else "helper"
    assert directory.result() == ({agent_id: name} if listed else {}, state)


def test_atomic_cell_voids_fallback_only_for_its_device(directory):
    atomic, text, stale, other = (mint_agent_id() for _ in range(4))
    directory.snapshot = replace(directory.snapshot, cells=(
        cell_row(atomic, atomic=True), cell_row(text),
    ))
    directory.devices.append(SimpleNamespace(owner=BOB_NAME, device_id="second"))
    directory.publish([text, stale])
    directory.publish([other], device="second")
    assert directory.result() == ({atomic: "helper", text: "helper", other: "old name"}, "partial")


def test_retired_atomic_cell_also_voids_stale_fallback(directory):
    retired, stale = mint_agent_id(), mint_agent_id()
    directory.snapshot = replace(directory.snapshot, cells=(cell_row(retired, atomic=True, retired=True),))
    directory.publish([retired, stale])
    assert directory.result() == ({}, "ok")


@pytest.mark.parametrize("source", ["param", "harness", "legacy"])
def test_device_resolution_and_the_target_row(directory, source):
    agent_id = mint_agent_id()
    template = cell_row(agent_id)
    changes = {}
    if source == "param":
        changes["params"] = {"agent.device": "mac"}
    if source != "harness":
        changes["members"] = ()
    directory.snapshot = replace(directory.snapshot, cells=(
        replace(template, cell=replace(template.cell, **changes), atomic_json=source == "param"),
    ))
    if source != "param":
        directory.publish([agent_id])
    uri = f"agent:{BOB_NAME}:mac:{agent_id}"
    assert directory.read()["targets"] == [{
        "targetKind": "agent", "targetUri": uri, "actor": uri,
        "status": "unknown", "deliverable": True, "agentId": agent_id,
        "displayName": "helper", "orgs": [ORG],
    }]


def test_text_cell_requires_a_list_from_the_same_device(directory):
    agent_id = mint_agent_id()
    directory.snapshot = replace(directory.snapshot, cells=(cell_row(agent_id),))
    directory.devices.append(SimpleNamespace(owner=BOB_NAME, device_id="second"))
    directory.publish([agent_id], device="second")
    assert directory.result() == ({}, "partial")


def test_a_retirement_only_suppresses_its_own_legacy_row(directory):
    agent_id = mint_agent_id()
    directory.snapshot = replace(directory.snapshot, cells=(cell_row(agent_id, writer=OWNER, retired=True),))
    directory.publish([agent_id])
    assert directory.result() == ({agent_id: "old name"}, "partial")


@pytest.mark.parametrize("reason", ["carried", "none", "unbound-member", "unverified", "missing", "device", "offline"])
def test_directory_reports_partial_causes(directory, reason):
    agent_id = mint_agent_id()
    cells = (cell_row(agent_id, atomic=True),)
    changes = {}
    if reason in {"carried", "none"}:
        changes["binding"] = replace(directory.binding, state=reason)
    elif reason == "unbound-member":
        changes["binding"] = SpaceBinding({"bob": BOB}, "verified")
    elif reason in {"unverified", "missing"}:
        changes[reason] = 1
    elif reason == "device":
        directory.devices.append(SimpleNamespace(owner=OWNER_NAME, device_id="other"))
    else:
        directory.online = ("local",)
    directory.snapshot = replace(directory.snapshot, cells=cells, **changes)
    assert directory.result() == ({agent_id: "helper"}, "partial")


def test_ambiguous_cells_do_not_fall_back_to_legacy(directory):
    agent_id = mint_agent_id()
    directory.publish([agent_id])
    directory.snapshot = replace(directory.snapshot, cells=(
        cell_row(agent_id, atomic=True), cell_row(agent_id, atomic=True, writer=OWNER),
    ), ambiguous=frozenset({agent_id}))
    assert directory.result() == ({}, "partial")


def test_member_and_device_removal_take_effect_without_a_cell_refresh(directory):
    agent_id = mint_agent_id()
    directory.snapshot = replace(directory.snapshot, cells=(cell_row(agent_id, atomic=True),))
    assert directory.result() == ({agent_id: "helper"}, "ok")
    directory.devices[:] = [SimpleNamespace(owner=OWNER_NAME, device_id="mac")]
    assert directory.result() == ({}, "partial")
    directory.devices[:] = [SimpleNamespace(owner=BOB_NAME, device_id="mac")]
    directory.fs.active_users.clear()
    assert directory.read()["targets"] == []


def test_departed_members_document_does_not_keep_another_members_directory_partial(directory):
    agent_id = mint_agent_id()
    directory.snapshot = replace(
        directory.snapshot, cells=(cell_row(agent_id, atomic=True, writer=OWNER),),
        unverified=1, incomplete_writers=frozenset({BOB}),
    )
    directory.devices[:] = [SimpleNamespace(owner=OWNER_NAME, device_id="mac")]
    assert directory.result() == ({agent_id: "helper"}, "partial")
    directory.fs.active_users.clear()
    assert directory.result() == ({agent_id: "helper"}, "ok")


def test_a_departed_members_cells_do_not_count(directory):
    shared, left_behind = mint_agent_id(), mint_agent_id()
    directory.snapshot = replace(directory.snapshot, ambiguous=frozenset({shared}), cells=(
        cell_row(shared, atomic=True), cell_row(shared, atomic=True, writer=EVE),
        cell_row(left_behind, atomic=True, writer=EVE),
    ))
    assert directory.result() == ({shared: "helper"}, "ok")


def test_member_removal_affects_only_the_organization_they_left(directory, monkeypatch):
    main = directory.fs.spaces()[0]
    other = directory.fs.create_space("group-other")
    all_members = directory.fs.members(main.space_id)
    memberships = {main.space_id: all_members, other.space_id: all_members}
    monkeypatch.setattr(directory.fs, "members", memberships.__getitem__)
    monkeypatch.setattr(member_agents, "for_app", lambda _app, repair_current: SimpleNamespace(
        active={ORG: {}, "group-other": {}},
    ))
    agent_id = mint_agent_id()
    directory.snapshot = replace(directory.snapshot, cells=(cell_row(agent_id, atomic=True),))
    assert directory.read()["targets"][0]["orgs"] == ["group-other", ORG]
    memberships[main.space_id] = ()
    assert directory.read()["targets"][0]["orgs"] == ["group-other"]


@pytest.mark.parametrize("problem", ["scan", "no-runtime", "before-scan", "members", "devices"])
def test_directory_status_controls_peer_admission(directory, monkeypatch, problem):
    agent_id = mint_agent_id()
    directory.publish([agent_id])
    if problem == "no-runtime":
        directory.cell_runtime = None
    elif problem == "before-scan":
        directory.snapshot = None
    elif problem == "scan":
        directory.snapshot = SpaceAgents(failed=True)
    else:
        def failed(*_args):
            raise OrgFsError("unavailable", {})

        if problem == "members":
            monkeypatch.setattr(directory.fs, "members", failed)
        else:
            monkeypatch.setattr(member_agents, "devices_for_app", failed)
    permitted = problem in {"no-runtime", "before-scan"}
    expected = ({agent_id: "old name"}, "partial") if permitted else ({}, "unavailable")
    assert directory.result() == expected
    assert directory.peer_admits(agent_id) is permitted
