"""Exercise the roster gate through resident pull, blob and update sync."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.orgfs_binding import TailnetDeviceOwners
from mobe.core.edge.adapters.storage.replicated_spaces.network import supplier_health
from mobe.core.edge.adapters.storage.replicated_spaces.sync import SyncError, pull
from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import UpdateFrame, encode_update

from ..convergence.team import settle
from ..support import Peers


@pytest.fixture
def roster_sync(peers: Peers, monkeypatch: pytest.MonkeyPatch):
    owner = peers.add("node-owner", "user:owner@example")
    reader = peers.add("node-reader", "user:reader@example")
    space = owner.fs.create_space("team").space_id
    owner.fs.invite(space, reader.author, "rw")
    owner.sync(space)
    reader.fs.join(space)
    settle((owner, reader), space)
    sync = reader.sync(space)
    assert reader.runtime is not None
    roster = SimpleNamespace(now=0.0, principal=owner.author)
    sleeps, jobs, queries = [], [], []

    def status():
        if roster.principal is None:
            raise TimeoutError("roster read timed out")
        return {"tailnets": [{"tailnetId": "test", "memberReady": True, "members": [
            {"deviceId": owner.node_id, "owner": roster.principal, "state": "active"},
        ]}]}

    def sleep(seconds):
        sleeps.append(seconds)
        roster.now += seconds

    def submit(job, node):
        jobs.append((job, node))
        return True

    query = sync.session.query

    def record_query(key, payload, **kwargs):
        queries.append(key)
        return query(key, payload, **kwargs)

    def run_job():
        assert len(jobs) == 1
        job, node = jobs.pop()
        job(node)
        assert jobs == []

    def clock():
        return roster.now

    hint = TailnetDeviceOwners(status, ttl=1.0, clock=clock)
    reader.runtime.bind_device_owner_hint(hint)
    monkeypatch.setattr(supplier_health, "time", SimpleNamespace(monotonic=clock, sleep=sleep))
    monkeypatch.setattr(pull, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(sync, "_submit_worker", submit)
    monkeypatch.setattr(sync.session, "query", record_query)
    return SimpleNamespace(
        owner=owner, reader=reader, space=space, sync=sync, roster=roster,
        sleeps=sleeps, run_job=run_job, queries=queries,
        local=sync._supplier_sync_local_health, shared=sync._supplier_sync_health,
    )


def test_unreadable_roster_refuses_pull_blob_and_update_without_transport(roster_sync):
    rig = roster_sync
    rig.roster.principal = None
    supplier = rig.owner.node_id
    with pytest.raises(SyncError) as pull:
        rig.sync.sync_from(supplier)
    with pytest.raises(SyncError) as blob:
        rig.sync.fetch_blob(supplier, "0" * 64)
    rejected = rig.sync.rejected_updates
    vector = rig.owner.fs.sync_host(rig.space).read_vectors(("meta",))["meta"]
    rig.sync._receive_update(encode_update(UpdateFrame(rig.space, supplier, "meta", vector, None)))

    assert [(caught.value.code, caught.value.details["reason"]) for caught in (pull, blob)] == [
        ("not-a-member", "roster-unavailable"), ("not-a-member", "roster-unavailable"),
    ]
    assert {str(caught.value) for caught in (pull, blob)} == {"the device roster could not be read"}
    assert rig.sync.rejected_updates == rejected + 1
    event, fields = rig.reader.events.seen[-1]
    assert (event, fields["reason"]) == ("orgfs.update.rejected", "roster-unavailable")
    assert rig.queries == []


def test_background_blob_request_refuses_an_unreadable_roster_then_recovers(roster_sync, monkeypatch):
    rig = roster_sync
    payload = b"background blob"
    digest = rig.owner.sync(rig.space).blob_store.put(rig.space, payload, reason="ref")
    store = rig.sync.blob_store
    candidates = rig.sync._candidate_peers

    def lose_roster_after_discovery():
        holders = candidates()
        rig.roster.now = 1.0
        rig.roster.principal = None
        return holders

    with monkeypatch.context() as outage:
        outage.setattr(rig.sync, "_candidate_peers", lose_roster_after_discovery)
        assert rig.sync.request_blob(digest).wait(5.0)
    assert rig.queries == []
    assert not store.contains(digest)

    rig.roster.now = 2.0
    rig.roster.principal = rig.owner.author
    assert rig.sync.request_blob(digest).wait(5.0)
    assert len(rig.queries) == 1
    assert store.get(rig.space, digest) == payload


def test_scheduled_pull_retries_and_can_be_scheduled_again_after_roster_recovers(roster_sync):
    rig = roster_sync
    supplier = rig.owner.node_id
    assert rig.sync.schedule_sync_from(supplier)
    rig.roster.now = 1.0
    rig.roster.principal = None
    rig.run_job()

    failures = [fields for event, fields in rig.reader.events.seen if event == "orgfs.sync.failed"]
    assert [(row["reason"], row["retryScheduled"]) for row in failures] == [
        ("roster-unavailable", True), ("roster-unavailable", False),
    ]
    assert rig.sleeps == [0.25]
    assert rig.queries == []
    for health in (rig.local, rig.shared):
        assert health.failure_count(supplier) == 0
        assert health.hold_remaining(supplier) == 0

    rig.roster.now = 2.0
    rig.roster.principal = rig.owner.author
    observed = len(rig.reader.events.seen)
    assert rig.sync.schedule_sync_from(supplier)
    rig.run_job()
    assert len(rig.queries) == 1
    assert rig.sleeps == [0.25]
    assert any(
        event == "orgfs.sync.completed" and fields["supplier"] == supplier
        for event, fields in rig.reader.events.seen[observed:]
    )
    for health in (rig.local, rig.shared):
        assert health.failure_count(supplier) == 0
        assert health.hold_remaining(supplier) == 0


def test_readable_nonmember_refusals_still_count_and_hold(roster_sync):
    rig = roster_sync
    supplier = rig.owner.node_id
    for count in range(1, 4):
        rig.roster.principal = rig.owner.author
        assert rig.sync.schedule_sync_from(supplier)
        rig.roster.now += 1.0
        rig.roster.principal = "user:outsider@example"
        rig.run_job()
        assert rig.local.failure_count(supplier) == count
        rig.roster.now += 1.0

    assert rig.local.hold_remaining(supplier) == 4.0
    assert rig.shared.failure_count(supplier) == 0
    assert rig.sleeps == []
    assert rig.queries == []
    rig.roster.principal = rig.owner.author
    assert not rig.sync.schedule_sync_from(supplier)


def test_roster_outage_releases_probe_without_changing_existing_failure_history(roster_sync):
    rig = roster_sync
    supplier = rig.owner.node_id
    for _ in range(3):
        rig.shared.record_failure(supplier, "supplier-offline")
    for _ in range(2):
        rig.local.record_failure(supplier, "not-a-member")
    rig.roster.now = 5.0
    assert rig.sync.schedule_sync_from(supplier)
    assert rig.shared.admit(supplier).reason == "supplier-probe"
    rig.roster.now = 6.0
    rig.roster.principal = None
    rig.run_job()

    assert rig.shared.failure_count(supplier) == 3
    assert rig.local.failure_count(supplier) == 2
    assert rig.shared.hold_remaining(supplier) == 0
    assert rig.local.hold_remaining(supplier) == 0
    assert rig.sleeps == [0.25]
    assert rig.queries == []
    rig.roster.now = 7.0
    rig.roster.principal = rig.owner.author
    assert rig.sync.schedule_sync_from(supplier)
    assert rig.shared.admit(supplier).reason == "supplier-probe"
    rig.run_job()
    assert len(rig.queries) == 1
    assert rig.shared.admit(supplier).allowed
