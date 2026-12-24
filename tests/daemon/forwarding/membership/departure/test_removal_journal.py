"""Exercise the removal journal through status and confirmed-device revocation alone."""

from dataclasses import replace
import json

import pytest

from mobe.core.edge.services.tailnet import TailnetService
from mobe.core.runtime.ports import (
    Binding, MemberRecord, MembershipSnapshot, Op, Readiness, RevokePlan, RevokeReceipt,
    RevokeRequest, TailnetError, TailnetPort, TailnetRow,
)


TARGET = Binding("root", "root", "root", True)
MEMBER = MemberRecord("bob", "b", "master", "server", "memory://b", "active")
TABLE = TailnetRow("root", "authority", 3, "a", True, members=(MEMBER,), authority_device_ids=("a",))


class Network:
    def __init__(self, table=TABLE):
        self.table = table
        self.reads = []
        self.writes = []

    def status(self, selection, deadline=None, *, refresh=False):
        self.reads.append((selection, deadline, refresh))
        return MembershipSnapshot("sidecar", selection, Readiness(True, True, True), (self.table,))

    def revoke_devices(self, target, selection, op):
        self.writes.append((target, selection, op))
        if len(self.writes) == 1:
            raise TimeoutError("lost reply")
        return RevokeReceipt(target, op.operation_id, "", "complete", True, selection.device_ids, result={"revision": 4})


def journal(home, network):
    from mobe.core.edge.services.tailnet import RemovalJournal

    return RemovalJournal(home, network)


def prepare(log, previous=None):
    return log.prepare_revoke(
        TARGET, RevokeRequest(owner="bob"), confirmed=previous is not None,
        operation_id=previous.operation_id if previous else None,
        device_ids=previous.device_ids if previous else None,
        seat_snapshot=None, local_device="a", operator="alice", deadline=1.5,
    )


def test_journal_is_separate_from_network():
    for method in ("prepare_revoke", "commit_revoke", "pending_self_leaves", "mark_revoke_projected", "forget_removals"):
        assert not hasattr(TailnetService, method)
        assert not hasattr(TailnetPort, method)


def test_secondary_authority_survives_snapshot_conversion(tmp_path):
    network = Network(replace(TABLE, authority_device_ids=("a", "b")))
    with pytest.raises(TailnetError) as error:
        prepare(journal(tmp_path, network))
    assert error.value.code == "LAST_AUTHORITY_REFUSED"
    assert network.reads == [(TARGET, 1.5, False)] and network.writes == []
    assert not list((tmp_path / "tailnet" / "removals").glob("*.json"))


def test_unknown_commit_resumes_identical_request_without_refresh(tmp_path):
    network = Network()
    log = journal(tmp_path, network)
    preview = prepare(log)
    plan = prepare(log, preview)
    assert isinstance(plan, RevokePlan) and plan.needs_upper_write
    options = dict(upper_receipt="committed", local_device="a", operator="alice", deadline=0.75)
    with pytest.raises(TimeoutError, match="lost reply"):
        log.commit_revoke(TARGET, plan, **options)
    path, = (tmp_path / "tailnet" / "removals").glob("*.json")
    pending = json.loads(path.read_bytes())
    assert pending["phase"] == "tailnet-pending" and pending["upperLayerReceipt"] == "committed"
    assert "revisionConflictProof" not in pending
    restarted = journal(tmp_path, network)
    resumed = prepare(restarted, plan)
    assert resumed.phase == "tailnet-pending" and not resumed.needs_upper_write
    receipt = restarted.commit_revoke(TARGET, resumed, **options)
    assert isinstance(receipt, RevokeReceipt) and not isinstance(receipt, RevokePlan)
    assert receipt.phase == "complete" and receipt.operation_id == preview.operation_id
    with pytest.raises(TypeError, match="RevokePlan"):
        restarted.commit_revoke(TARGET, receipt, **options)
    first, second = network.writes
    assert first == second
    target, selection, op = first
    assert target == TARGET and op == Op(preview.operation_id, 0.75)
    assert selection.device_ids == ("b",) and selection.expected_revision == 3 and selection.confirmed
    assert network.reads == [(TARGET, 1.5, False)] * 2


def test_missing_sidecar_and_missing_network_keep_distinct_errors(tmp_path):
    from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
    from mobe.core.edge.services.tailnet.sidecar.rpc import SidecarUnavailableError

    for rpc, kind, message in (
        (None, SidecarUnavailableError, "Tailnet sidecar unavailable."),
        (lambda op, params: {"tailnets": []}, ForwardingSidecarError, "Tailnet not initialized."),
    ):
        with pytest.raises(kind) as caught:
            prepare(journal(tmp_path, TailnetService(home=tmp_path, rpc=rpc)))
        assert type(caught.value) is kind and caught.value.code == "MEMBERSHIP_NOT_INITIALIZED"
        assert str(caught.value) == message
    assert not list((tmp_path / "tailnet" / "removals").glob("*.json"))


def test_member_conflict_refreshes_only_after_proven_rejection(tmp_path):
    from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
    from mobe.core.runtime.ports import AllLocal

    calls = []
    row = replace(TABLE, role="member").to_dict()

    def rpc(op, params, *, timeout):
        calls.append((op, params, timeout))
        if op == "member-revoke":
            raise ForwardingSidecarError("stale", code="REVISION_CONFLICT")
        if op == "roster-fetch":
            return {}
        assert op == "membership-status"
        return {"tailnets": [row]}

    network = TailnetService(home=tmp_path, rpc=rpc)
    with pytest.raises(ValueError, match="single network"):
        network.status(AllLocal(), refresh=True)
    assert not calls
    log = journal(tmp_path, network)
    intent = RevokeRequest(owner="bob", only_device="b", reason="self-leave")
    args = dict(local_device="b", operator="bob", deadline=0.75)
    initial = dict(confirmed=False, operation_id=None, device_ids=None, seat_snapshot=None)
    preview = log.prepare_revoke(TARGET, intent, **initial, **args)
    plan = log.prepare_revoke(TARGET, intent, confirmed=True, operation_id=preview.operation_id,
                              device_ids=preview.device_ids, seat_snapshot=None, **args)
    with pytest.raises(TailnetError) as caught:
        log.commit_revoke(TARGET, plan, upper_receipt="committed", **args)
    assert caught.value.code == "REVISION_CONFLICT"
    assert [op for op, _, _ in calls] == ["membership-status", "membership-status", "member-revoke"]
    refresh_calls = [(op, {"tailnetId": "root"}, 0.75) for op in ("roster-fetch", "membership-status")]
    path, = (tmp_path / "tailnet" / "removals").glob("*.json")
    before = path.read_bytes()
    del row["revision"]
    with pytest.raises(TailnetError) as incomplete:
        journal(tmp_path, network).prepare_revoke(TARGET, intent, **initial, **args)
    assert calls[3:] == refresh_calls
    assert incomplete.value.code == "INVALID_STATUS" and path.read_bytes() == before
    row["revision"] = 4
    refreshed = journal(tmp_path, network).prepare_revoke(TARGET, intent, **initial, **args)
    assert calls[5:] == refresh_calls
    assert refreshed.operation_id == plan.operation_id and refreshed.phase == "revision-confirmation"
    assert refreshed.revision_refresh["newRevision"] == 4
