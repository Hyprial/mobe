"""What runs beside a join gets its real result (#2625).

Two real applications with real storage replicas and the real owner cell. Only
the join itself is replaced: it holds the join lock of the organization until
the test releases it.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from mobe.core.domain.cells.kinds.org.cell_actor import org_cell_actors
from mobe.core.domain.cells.kinds.org.network import authorities, ipc
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
from mobe.core.domain.cells.kinds.user.device import address_path
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_OWNER,
    BOB_OWNER,
    joined_org as joined_org,
)

NEW_ADDRESS = "tcp://127.0.0.1:7449#psk-node-a"


@pytest.fixture
def beside_a_join(joined_org, monkeypatch):
    """The owner application while a join of its organization is held."""
    owner, member, org, space_id = joined_org
    entered, release = threading.Event(), threading.Event()
    joined = {"org": org, "spaceId": space_id, "steps": []}

    def join(_service, _link):
        entered.set()
        assert release.wait(60)
        return joined

    monkeypatch.setattr(OrgNetworkService, "join", join)
    with org_cell_actors(owner).use_org(org) as actor:
        actor._call_timeout_s = 5.0
        with ThreadPoolExecutor(max_workers=2) as pool:
            joining = pool.submit(actor.org_join, "link")
            try:
                assert entered.wait(20)
                yield owner, member, org, space_id, pool
                assert not joining.done(), "the join must still hold its lock here"
            finally:
                release.set()
            assert joining.result(timeout=30) == joined


def test_network_publish_and_rename_have_their_real_results(beside_a_join):
    owner, _member, org, space_id, pool = beside_a_join

    view = pool.submit(ipc.ipc_org_network, owner, {"org": org}).result(timeout=30)
    assert {row["deviceId"] for row in view["directory"][org]} == {"node-a", "node-b"}
    assert view["self"]["owner"] == ALICE_OWNER

    address_path(owner.mobe_home).write_text(NEW_ADDRESS, encoding="utf-8")
    published = pool.submit(ipc.publish_self_for_app, owner).result(timeout=30)
    assert published == {"published": [org], "skipped": [], "errors": []}
    facade = owner._require_orgfs_runtime().facade
    rows = {row.device_id: row.address for row in OrgFsDirectoryStore(facade).list_devices(org)}
    assert rows["node-a"] == NEW_ADDRESS

    renamed = {"spaceId": space_id, "name": "New name"}
    answered = pool.submit(METHOD_REGISTRY.invoke, owner, "org.rename", renamed)
    assert answered.result(timeout=30) == renamed
    assert facade.space_meta(space_id)["orgName"] == "New name"


def test_authority_projection_and_leave_processing_finish(beside_a_join, monkeypatch):
    """The real maintenance work of this organization needs nothing that the join holds."""
    owner, member, org, space_id, pool = beside_a_join
    facade = owner._require_orgfs_runtime().facade
    user = f"user:{BOB_OWNER}"
    (seat,) = [row for row in facade.members(space_id) if row.user == user]
    OrgFsDirectoryStore(member._require_orgfs_runtime().facade).put_leave_request(org, BOB_OWNER, {
        "org": org,
        "user": BOB_OWNER,
        "deviceId": "node-b",
        "requestedAt": "2026-10-03T12:00:00Z",
        "memberAddedAt": seat.added_at,
    })
    projected = []
    project = authorities.project

    def observed(service, name):
        try:
            project(service, name)
        finally:
            projected.append(name)

    monkeypatch.setattr(authorities, "project", observed)

    outcome = pool.submit(ipc.process_leave_requests_for_app, owner).result(timeout=60)

    assert projected == [org]
    assert [entry["user"] for entry in outcome["processed"]] == [BOB_OWNER]
    assert user not in {row.user for row in facade.members(space_id)}
