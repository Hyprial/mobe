"""An organization-agent scan shares the pass and publishes only to its view."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.network import member_agents
from mobe.core.domain.cells.org_agents import OrgAgentView
from mobe.core.domain.cells.runtime import CellRuntime
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.kernel import canonical_agent_uri
from tests.daemon.cells.org_agents.test_agent_view import agent, mint_agent_id
from tests.daemon.cells.org_agents.test_space_bindings import BOB, ISSUER, Space
from tests.daemon.cells.runtime.cell_runtime_support import identity_for
from tests.daemon.orgfs.coordinator.support import OWNER


@pytest.mark.parametrize("failure", [None, "index", "view", "spaces"])
def test_cell_runtime_pass_isolates_the_org_agent_view(tmp_path, monkeypatch, failure):
    space = Space(tmp_path / "cells.sqlite3")
    local, remote = agent(mint_agent_id(), BOB), agent(mint_agent_id())
    space.store(space.cell(OWNER, BOB))
    for cell, owner in ((local, BOB), (remote, OWNER)):
        space.store(cell, author=owner, path=cell_path("agent", cell.cell_id, owner))
    org = space.ref.org
    assert org is not None
    device = "mac"
    owner = OWNER.removeprefix("user:")
    uri = canonical_agent_uri(owner, device, remote.binding.value)
    member_agents.MemberAgentDirectory(space.owner.fs).publish(org, owner, device, [{
        "agentId": remote.binding.value, "agent": uri,
        "name": "legacy name", "owner": OWNER, "deviceId": device,
    }])
    space.cluster.settle()

    def failed(*_args):
        raise RuntimeError("scan failed")

    view = OrgAgentView(space.bob.fs, space.bindings)
    spaces_seen = []

    def read_spaces():
        spaces_seen.append(space.ref)
        if failure == "spaces" and len(spaces_seen) == 1:
            raise RuntimeError("space enumeration failed")
        return (space.ref,)

    runtime = CellRuntime(
        fs=space.bob.fs, spaces=SimpleNamespace(read_spaces=read_spaces),
        cache=space.cache, identity=identity_for(BOB, ISSUER), org_agent_view=view,
    )
    try:
        orgfs = SimpleNamespace(
            facade=space.bob.fs, node_id=space.bob.node_id,
            status=lambda _space: SimpleNamespace(holders_online=(space.bob.node_id,)),
        )
        app = SimpleNamespace(
            owner=BOB, _require_orgfs_runtime=lambda: orgfs, current_cell_runtime=lambda: runtime,
        )
        monkeypatch.setattr(member_agents, "for_app", lambda _app, repair_current: SimpleNamespace(active={org: {}}))
        monkeypatch.setattr(member_agents, "devices_for_app", lambda _app, _org: [
            SimpleNamespace(owner=owner, device_id=device),
        ])
        assert runtime.org_agents(space.id) is None
        assert member_agents.chat_directory_for_app(app)["targets"][0]["displayName"] == "legacy name"
        if failure == "view":
            monkeypatch.setattr(view, "refresh", failed)
        elif failure == "index":
            monkeypatch.setattr(runtime, "_refresh", failed)
        runtime.run_once()
        result = runtime.org_agents(space.id)
        assert result is not None
        assert result.failed is (failure in {"view", "spaces"})
        directory = member_agents.chat_directory_for_app(app)
        if result.failed:
            assert directory == {"targets": [], "orgDirectoryStatus": {org: "unavailable"}}
        else:
            assert {row.agent_id for row in result.cells} == {local.binding.value, remote.binding.value}
            assert directory["orgDirectoryStatus"] == {org: "partial"}
            assert [(row["targetUri"], row["displayName"]) for row in directory["targets"]] == [(uri, "helper")]
        assert runtime.lookup(remote.cell_id) is None
        assert (runtime.lookup(local.cell_id) is not None) is (failure not in {"index", "spaces"})
        assert spaces_seen == [space.ref]
        if failure == "spaces":
            runtime.run_once()
            assert member_agents.chat_directory_for_app(app)["targets"][0]["displayName"] == "helper"
    finally:
        runtime.close()
        space.close()
