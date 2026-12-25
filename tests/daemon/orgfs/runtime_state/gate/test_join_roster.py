"""Join admission and retry when the device roster cannot be read."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.orgfs_binding import TailnetDeviceOwners
from mobe.core.domain.cells.kinds.org.network import service as org_network
from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.holders import HolderRounds, join_error_rank

from ..support import Peers


def _join_with_roster(peers: Peers, monkeypatch: pytest.MonkeyPatch, scenario: str):
    owner = peers.add("node-owner", "user:owner@example")
    member = peers.add("node-member", "user:member@example")
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, member.author, "rw")
    runtime = member.runtime
    assert runtime is not None
    if scenario in {"local-nonmember", "local-member"}:
        directory = member.fs.create_space("group-test").space_id
        principal = owner.author if scenario == "local-member" else "user:outsider@example"
        monkeypatch.setattr(runtime, "_device_owner_index", lambda space: (
            {owner.node_id: principal} if space == directory else {}
        ))

    clock = 0.0
    reads, attempts, waits = [], [], []

    def monotonic():
        return clock

    def status():
        reads.append(clock)
        if scenario != "readable-nonmember" and (scenario != "recovers" or len(reads) == 1):
            raise TimeoutError("roster read timed out")
        principal = owner.author if scenario == "recovers" else "user:outsider@example"
        return {"tailnets": [{"memberReady": True, "tailnetId": "t-1", "members": [
            {"deviceId": owner.node_id, "owner": principal, "state": "active"},
        ]}]}

    def join(space, *, timeout=None):
        """Record the limit from the fake clock; the real join must not race it in real time."""
        attempts.append(timeout)
        return member.fs.join(space)

    def sleep(seconds):
        nonlocal clock
        assert space_id not in {info.space_id for info in member.fs.spaces()}
        waits.append(seconds)
        clock += seconds

    monkeypatch.setattr(org_network, "time", SimpleNamespace(monotonic=monotonic))
    service = object.__new__(org_network.OrgNetworkService)
    service._fs = SimpleNamespace(join=join)
    service._sleep = sleep
    service._join_budget = JoinBudget(clock=monotonic)
    service._join_timeout_seconds = 1.25
    if scenario == "shared-deadline":
        clock = 104.25
    hint = TailnetDeviceOwners(status, clock=monotonic)
    if scenario not in {"readable-nonmember", "failed-in-join"}:
        assert hint(owner.node_id) is None
    runtime.bind_device_owner_hint(hint)
    return service, space_id, member, reads, attempts, waits


def test_join_retries_within_backoff_and_admits_after_roster_recovers(peers, monkeypatch):
    service, space_id, member, reads, attempts, waits = _join_with_roster(peers, monkeypatch, "recovers")

    service._join_with_retry(space_id, await_reconciliation=True)

    assert space_id in {info.space_id for info in member.fs.spaces()}
    assert reads == [0.0, 1.0]
    assert attempts == [1.25, 0.75, 0.25]
    assert waits == [0.5, 0.5]


@pytest.mark.parametrize("scenario", ["readable-nonmember", "local-nonmember"])
def test_join_refuses_a_known_nonmember_on_the_first_attempt(peers, monkeypatch, scenario):
    service, space_id, member, reads, attempts, waits = _join_with_roster(peers, monkeypatch, scenario)

    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry(space_id, await_reconciliation=True)

    assert caught.value.code == "not-a-member"
    assert caught.value.details["reason"] == "supplier-not-member"
    assert space_id not in {info.space_id for info in member.fs.spaces()}
    assert reads == [0.0]
    assert attempts == [1.25]
    assert waits == []


def test_current_directory_member_can_supply_a_join_during_backoff(peers, monkeypatch):
    service, space_id, member, reads, attempts, waits = _join_with_roster(peers, monkeypatch, "local-member")

    service._join_with_retry(space_id, await_reconciliation=True)

    assert space_id in {info.space_id for info in member.fs.spaces()}
    assert reads == [0.0]
    assert attempts == [1.25]
    assert waits == []


@pytest.mark.parametrize(
    "scenario,expected_reads,expected_attempts,expected_waits",
    [
        ("space-deadline", [0.0, 1.0], [1.25, 0.75, 0.25], [0.5, 0.5, 0.25]),
        ("shared-deadline", [104.25], [0.75, 0.25], [0.5, 0.25]),
        ("failed-in-join", [0.0, 1.0], [1.25, 0.75, 0.25], [0.5, 0.5, 0.25]),
    ],
)
def test_unreadable_roster_fails_closed_until_deadline(
    peers, monkeypatch, scenario, expected_reads, expected_attempts, expected_waits,
):
    service, space_id, member, reads, attempts, waits = _join_with_roster(peers, monkeypatch, scenario)

    with pytest.raises(OrgFsError) as caught:
        service._join_with_retry(space_id, await_reconciliation=True)

    assert caught.value.code == "not-a-member"
    assert caught.value.details["reason"] == "roster-unavailable"
    assert "roster could not be read" in str(caught.value)
    assert space_id not in {info.space_id for info in member.fs.spaces()}
    assert reads == expected_reads
    assert attempts == expected_attempts
    assert waits == expected_waits


def test_join_error_order_keeps_a_roster_refusal_ahead_of_definite_denials():
    errors = [
        OrgFsError("no-holder-online"),
        OrgFsError("not-a-member", {"reason": "supplier-not-online"}),
        OrgFsError("unavailable", {"reason": "holder-not-ready"}),
        OrgFsError("unavailable", {"reason": "busy"}),
        OrgFsError("invalid-argument"),
        OrgFsError("not-a-member", {"reason": "supplier-not-member"}),
        OrgFsError("not-a-member", {"reason": "roster-unavailable"}),
    ]
    assert all(join_error_rank(left) < join_error_rank(right) for left, right in zip(errors, errors[1:]))


@pytest.mark.parametrize("reason,asked", [
    ("roster-unavailable", ["busy", "refusing", "busy"]),
    ("supplier-not-member", ["busy", "refusing"]),
])
def test_only_a_definite_refusal_stops_asking_a_busy_holder(reason, asked):
    rounds = HolderRounds(["busy", "refusing"], lambda _seconds: False)
    seen = []
    for holder, _until in rounds:
        seen.append(holder)
        if len(seen) == 3:
            break
        rounds.failed(holder, OrgFsError("unavailable", {"reason": "busy"}) if holder == "busy"
                      else OrgFsError("not-a-member", {"reason": reason}))
    assert seen == asked
