"""What runs beside or right after a join gets its real result (#2625).

Two real applications with real storage replicas and the real owner cell. Only
the join itself is replaced: it holds the join lock of the organization until
the test releases it. The leave after a late last turn replaces the steps of the
leave as well.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from mobe.core.domain.cells.kinds.org.cell_actor import org_cell_actors
from mobe.core.domain.cells.kinds.org.cell_actor.actor import _RunCommand
from mobe.core.domain.cells.kinds.org.network import authorities, ipc
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
from mobe.core.domain.cells.kinds.user.device import address_path
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import ActorCell, AdmissionResult
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_OWNER,
    BOB_OWNER,
    joined_org as joined_org,
)

from .support import watch_join_lock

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


@pytest.mark.parametrize("leave_starts", ["after the join", "while the join holds its lock"])
def test_a_late_last_turn_of_a_join_does_not_undo_the_leave_that_follows(
    joined_org, monkeypatch, leave_starts
):
    """The late refresh runs before the leave's own, so the organization stays left.

    Real: the actor, its host and mailbox, the join lock, both snapshots and
    the owner's storage. Stubbed on the service: the steps of the join, which
    leave the turn occupied, and ``leave_prepare``, ``leave_settle`` and
    ``leave_complete``, which only record that they ran.
    """
    owner, _member, org, space_id = joined_org
    actor = org_cell_actors(owner).for_org(org)
    assert actor.snapshot().writable and not actor.snapshot().retired
    lock = watch_join_lock(actor)
    in_steps, end_steps, release_turn = (threading.Event() for _ in range(3))
    leave_queued = threading.Event()
    refreshes, leave_steps = [], []
    joined = {"org": org, "spaceId": space_id, "steps": []}

    def join(_service, _link):
        in_steps.set()
        assert end_steps.wait(30)
        busy = _RunCommand(fn=lambda: release_turn.wait(60))
        assert actor._cell.tell(busy) is AdmissionResult.ACCEPTED
        actor._call_timeout_s = 0.2
        return joined

    def prepare(_service, _org, **_params):
        leave_steps.append("prepare")
        return {"phase": "orgfs-pending", "operationId": "leave-1"}

    def complete(_service, _org, _operation):
        leave_steps.append("complete")
        return {"phase": "complete", "operationId": "leave-1"}

    monkeypatch.setattr(OrgNetworkService, "join", join)
    monkeypatch.setattr(OrgNetworkService, "leave_prepare", prepare)
    monkeypatch.setattr(
        OrgNetworkService, "leave_settle", lambda *_args: leave_steps.append("settle")
    )
    monkeypatch.setattr(OrgNetworkService, "leave_complete", complete)

    release_lock = lock.release

    def release_with_a_patient_limit():
        actor._call_timeout_s = 30.0
        release_lock()

    lock.release = release_with_a_patient_limit

    refresh = actor._refresh_snapshot

    def recorded_refresh(*, retired=None):
        snapshot = refresh(retired=retired)
        refreshes.append(retired)
        return snapshot

    actor._refresh_snapshot = recorded_refresh
    tell = ActorCell.tell

    def observed_tell(cell, message):
        admission = tell(cell, message)
        name = getattr(getattr(message, "fn", None), "__qualname__", "")
        if name == "OrgCellActor.org_leave.<locals>._prepare":
            assert admission is AdmissionResult.ACCEPTED
            leave_queued.set()
        return admission

    monkeypatch.setattr(ActorCell, "tell", observed_tell)

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            joining = pool.submit(actor.org_join, "link")
            assert in_steps.wait(20)
            if leave_starts == "after the join":
                end_steps.set()
                assert joining.result(timeout=30) == joined
                leaving = pool.submit(actor.org_leave, confirmed=True)
            else:
                leaving = pool.submit(actor.org_leave, confirmed=True)
                assert lock.awaited.wait(20)
                end_steps.set()
                assert joining.result(timeout=30) == joined
            assert leave_queued.wait(20)
            assert refreshes == [] and leave_steps == []
        finally:
            end_steps.set()
            release_turn.set()
        assert leaving.result(timeout=30)["phase"] == "complete"

    assert refreshes == [False, True]
    assert leave_steps == ["prepare", "settle", "complete"]
    snapshot = actor.snapshot()
    assert snapshot.retired and not snapshot.writable
