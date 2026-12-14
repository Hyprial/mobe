"""Organization joins using only the per-home Tailnet port for membership."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget
from mobe.core.edge.services.forwarding.membership import AttachReceipt
from mobe.core.edge.services.tailnet import bind, receipt_path
from mobe.core.runtime.ports import RedeemInvite, ResumeReceipt, Scope
from mobe.identity import ORG_META_DOC, decode_invite
from tests.daemon.org.network.test_org_network_service import (
    FakeFs, INVITER_ADDRESS, OWN_ADDRESS, Recorder, _create_org_spaces, _invite_link, _service,
)
from tests.support.tailnet_membership import make_tailnet_service, member

from tests.daemon.forwarding.membership.surface.test_network_membership import (
    _freeze_invite_clock, _seed_home,
)

ROOT = "space-group-acme"
MAPPING = [("map-peer", "node-0", "addr-peer"), ("map-peer", "node-b", INVITER_ADDRESS), ("redial",)]


@pytest.fixture
def joining(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _seed_home(tmp_path)
    _freeze_invite_clock(monkeypatch)
    fs = FakeFs()
    _create_org_spaces(fs)
    sidecar = fs.membership_sidecar
    peer = member("peer", "node-0", address="addr-peer")
    peer["masterPublic"] = "nodekey:" + "0" * 64
    sidecar.tailnets[ROOT]["members"]["node-0"] = peer
    recorder = Recorder()
    port = Mock(wraps=make_tailnet_service(
        tmp_path, rpc=sidecar.membership_request, own_address=lambda: OWN_ADDRESS,
    ))
    service = _service(fs, tmp_path, recorder=recorder, membership_request=None, tailnet=port)
    return service, fs, port, recorder


def test_redeem_then_consume_then_announce_and_resume_without_redeeming(joining, tmp_path: Path) -> None:
    service, fs, port, _ = joining
    sidecar = fs.membership_sidecar
    parsed = decode_invite(_invite_link())
    clock = [0.0]
    service._join_budget = JoinBudget(clock=lambda: clock[0])
    target = bind(Scope(local_scope_id=ROOT))

    def consume() -> None:
        assert [name for name, _ in sidecar.calls] == ["membership-status", "invite-redeem"]
        assert json.loads(receipt_path(tmp_path, ROOT).read_text())["state"] == "complete"
        clock[0] = 100.0

    consumed = Mock(side_effect=consume)
    fresh = service._attach_tailnet(parsed, on_redeemed=consumed)
    consumed.assert_called_once_with()
    bound, entry, op = port.join.call_args.args
    assert bound == target
    assert isinstance(entry, RedeemInvite) and not entry.announce
    assert op.deadline == 105.0
    assert fresh.redeemed and fresh.announced
    assert sidecar.timeouts[-1] == ("member-announce", 5.0)
    sidecar.calls.clear()
    resumed = service._attach_tailnet(parsed, resuming=True, on_redeemed=consumed)
    consumed.assert_called_once_with()
    bound, entry, op = port.join.call_args.args
    assert bound == target
    assert isinstance(entry, ResumeReceipt) and entry.expected_stage == "complete"
    assert entry.invite_id == parsed.tailnet["inviteId"] and entry.announce
    assert op.deadline == 5.0
    assert resumed.already_redeemed and not resumed.redeemed and resumed.announced
    assert resumed.operation_id == fresh.operation_id
    assert [name for name, _ in sidecar.calls] == ["membership-status", "member-announce"]
    assert 0 < sidecar.timeouts[-1][1] <= 5.0


def test_root_join_maps_peers_before_redial_and_refuses_duplicate(joining) -> None:
    service, fs, _, recorder = joining
    link = _invite_link()
    assert service.join(link)["org"] == "group-acme"
    assert recorder.calls == MAPPING * 2
    with pytest.raises(OrgNetworkError) as duplicate:
        service.join(link)
    assert duplicate.value.code == "INVITE_CONSUMED"
    assert [name for name, _ in fs.membership_sidecar.calls if name != "membership-status"] == [
        "invite-redeem", "member-announce",
    ]


def test_child_scope_keeps_root_receipt_and_peer_mapping(joining, tmp_path: Path) -> None:
    service, fs, port, recorder = joining
    child = "space-group-dept"
    root = decode_invite(_invite_link())
    service._redeem_tailnet(root)
    authority = root.tailnet["authority"]
    issuer = fs.membership_sidecar.for_device(authority["owner"], authority["deviceId"])
    invite = issuer.membership_request("invite-create", {
        "operationId": "issue-child", "tailnetId": ROOT, "spaceId": child,
        "expiresAtMs": issuer.now_ms + 60_000,
    })["invite"]
    parsed = replace(
        root, org="group-dept", space_id=child, tailnet=invite,
        acl_space_id=child + "-acl", parent_org="group-acme",
    )
    receipt = service._redeem_tailnet(parsed)
    assert receipt.redeemed and receipt.invite_id == invite["inviteId"]
    target = bind(Scope(local_scope_id=child, tailnet_id=ROOT, owns_network=False))
    assert port.join.call_args.args[0] == target
    assert receipt_path(tmp_path, ROOT).exists()
    assert not receipt_path(tmp_path, child).exists()
    expected = AttachReceipt(target=target, mapped_peers=("node-0", "node-b"), redialed=True)
    assert service._connect_join_peers(parsed) == expected
    fs.create_space(parsed.org)
    fs.docs[(child, ORG_META_DOC)] = json.dumps({
        "state": "active", "parent": parsed.parent_org, "parentSpaceId": ROOT, "tailnetId": ROOT,
    })
    assert service._connect_org_peers(parsed.org) == expected
    assert recorder.calls == MAPPING * 2


def test_failure_and_budget_exhaustion_stop_before_announcement(joining) -> None:
    service, fs, _, recorder = joining
    parsed = decode_invite(_invite_link())
    sidecar = fs.membership_sidecar
    sidecar.failures["invite-redeem"] = "AUTHORITY_UNREACHABLE"
    consume = Mock()
    with pytest.raises(OrgNetworkError) as failed:
        service._attach_tailnet(parsed, on_redeemed=consume)
    assert failed.value.code == "AUTHORITY_UNREACHABLE"
    consume.assert_not_called()
    del sidecar.failures["invite-redeem"]
    clock = [0.0]
    service._join_budget = JoinBudget(clock=lambda: clock[-1])
    consume.side_effect = lambda: clock.append(106.0)
    for resuming in (False, True):
        calls_before = len(sidecar.calls)
        with pytest.raises(OrgNetworkError) as expired:
            service._attach_tailnet(parsed, resuming=resuming, on_redeemed=consume)
        if resuming:
            assert len(sidecar.calls) == calls_before
        assert expired.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
        assert expired.value.details == {"operation": "join", "leg": "member-announce", "budgetSeconds": 105}
    consume.assert_called_once_with()
    assert not any(op == "member-announce" for op, _ in sidecar.calls)
    assert recorder.calls == []


def test_failed_local_consumption_does_not_announce_or_redeem_twice(joining) -> None:
    service, fs, _, _ = joining
    parsed = decode_invite(_invite_link())
    with pytest.raises(OSError, match="write failed"):
        service._attach_tailnet(parsed, on_redeemed=Mock(side_effect=OSError("write failed")))
    assert [name for name, _ in fs.membership_sidecar.calls] == ["membership-status", "invite-redeem"]
    consumed = Mock()
    result = service._attach_tailnet(parsed, on_redeemed=consumed)
    consumed.assert_called_once_with()
    assert result.already_redeemed and result.announced
    assert [name for name, _ in fs.membership_sidecar.calls if name != "membership-status"] == [
        "invite-redeem", "member-announce",
    ]
