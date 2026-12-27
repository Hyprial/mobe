# Decision record (tailnet-module-unification slice 2, 2026-12-12):
# - Fail-first unit tests for internal immutable typed join contracts
#   (RedeemInvite, ResumeReceipt, JoinReceipt, TailnetJoinPort, TailnetPort)
#   and TailnetService.join.
# - Covers root and inherited sub-space join (targeting root network while
#   preserving sub local scope), stable redeem-<inviteId> operation identity,
#   interrupted redemption recovery before/after sidecar commit, two-step
#   redeem -> ResumeReceipt(announce=True) with zero upward callbacks,
#   shared deadline budgeting, pin mismatch / explicit repin, store-loss
#   guard, stale permanent code refusal, and fresh-invite recovery.
"""Focused tests for unified tailnet join port and service."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.services.tailnet import pin_authority
from mobe.core.edge.services.tailnet import (
    EXPIRED_REDEMPTION_TEXT,
    TailnetService,
    read_degraded_redemption,
    receipt_path,
    record_degraded_redemption,
)
from mobe.core.runtime.ports import (
    InviteGrant,
    JoinReceipt,
    Op,
    RedeemInvite,
    ResumeReceipt,
    Scope,
    TailnetError,
    TailnetJoinPort,
    TailnetPort,
)

from .support import StoreOnlySidecarDouble, synth_key


def _issue_invite(
    authority: StoreOnlySidecarDouble,
    auth_home: Path,
    *,
    tailnet_id: str = "space-root",
    space_id: str | None = None,
    bound_peer: StoreOnlySidecarDouble | None = None,
) -> dict[str, Any]:
    service = TailnetService(
        home=auth_home,
        rpc=authority.membership_request,
        keys=authority.key_port(),
    )
    if space_id is None or space_id == tailnet_id:
        target = service.bind(Scope(local_scope_id=tailnet_id))
        local_scope = tailnet_id
    else:
        target = service.bind(
            Scope(
                local_scope_id=space_id,
                tailnet_id=tailnet_id,
                owns_network=False,
                parent_scope_id=tailnet_id,
            )
        )
        local_scope = space_id
    kwargs: dict[str, Any] = {}
    if bound_peer is not None:
        server = authority.tailnets[tailnet_id]["authority"]["serverPublic"]
        kwargs = {
            "bound_owner": bound_peer.local["owner"],
            "bound_subject": "sub-" + bound_peer.local["owner"],
            "bound_client_public": synth_key(bound_peer.local["masterPublic"] + server),
        }
    grant = InviteGrant(
        space_id=local_scope,
        expires_at_ms=authority.now_ms + 600_000,
        **kwargs,
    )
    receipt = service.invite(
        target,
        grant,
        Op(operation_id="issue-" + local_scope + "-" + str(len(authority.calls))),
    )
    return receipt.to_dict()["invite"]


def test_runtime_ports_exports_join_contracts() -> None:
    import mobe.core.runtime.ports as ports

    for name in (
        "JoinEntry",
        "JoinReceipt",
        "JoinStage",
        "RedeemInvite",
        "ResumeReceipt",
        "TailnetJoinPort",
        "TailnetPort",
    ):
        assert hasattr(ports, name)
        assert name in ports.__all__
    assert TailnetJoinPort in TailnetPort.__mro__
    assert hasattr(TailnetService, "join")


def test_fresh_announcement_requires_a_completed_unannounced_receipt_and_time(tmp_path: Path) -> None:
    from dataclasses import replace

    calls = []

    def rpc(op, params, *, timeout):
        calls.append((op, params["tailnetId"], params["address"], timeout))
        return {"revision": 3}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-root"))
    receipt = JoinReceipt(target, "redeem-one", "one", redeemed=True, revision=2)
    for invalid, deadline, code in (
        (replace(receipt, redeemed=False), 1.0, "BAD_REQUEST"),
        (replace(receipt, announced=True), 1.0, "BAD_REQUEST"),
        (receipt, 0.0, "MEMBERSHIP_SIDECAR_TIMEOUT"),
    ):
        with pytest.raises(TailnetError) as refused:
            service.announce_join(invalid, address="addr-local", deadline=deadline)
        assert refused.value.code == code
    assert calls == []
    result = service.announce_join(receipt, address="addr-local", deadline=1.5)
    assert result == replace(receipt, announced=True, revision=3)
    assert calls == [("member-announce", "space-root", "addr-local", 1.5)]


def test_join_redeem_and_resume_announce_two_step_with_no_upward_callbacks(
    tmp_path: Path,
) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-root")
    peer = authority.for_peer(owner="bob", device_id="node-b")
    invite = _issue_invite(authority, tmp_path / "auth", bound_peer=peer)

    joiner_home = tmp_path / "bob"
    service = TailnetService(
        home=joiner_home,
        rpc=peer.membership_request,
        keys=peer.key_port(),
    )
    target = service.bind(Scope(local_scope_id="space-root"))

    wrong_peer = authority.for_peer(owner="mallory", device_id="node-m")
    wrong_service = TailnetService(
        home=tmp_path / "mallory",
        rpc=wrong_peer.membership_request,
        keys=wrong_peer.key_port(),
    )
    with pytest.raises(TailnetError) as wrong_err:
        wrong_service.join(
            target,
            RedeemInvite(invite=invite, announce=False),
            Op(operation_id="join-wrong-peer"),
        )
    assert wrong_err.value.code == "INVITE_INVALID"
    assert "node-m" not in authority.tailnets["space-root"]["members"]

    redeemed = service.join(
        target,
        RedeemInvite(invite=invite, announce=False),
        Op(operation_id="join-op-1", deadline=30.0),
    )

    assert isinstance(redeemed, JoinReceipt)
    assert redeemed.target == target
    assert redeemed.invite_id == invite["inviteId"]
    assert redeemed.operation_id == "redeem-" + invite["inviteId"]
    assert redeemed.redeemed is True
    assert redeemed.already_redeemed is False
    assert redeemed.announced is False
    assert redeemed.device_id == "node-b"
    assert redeemed.revision == 2

    disk = json.loads(receipt_path(joiner_home, "space-root").read_text())
    assert disk["state"] == "complete"
    assert disk["redemption"] == {
        "operationId": "redeem-" + invite["inviteId"],
        "invite": invite,
    }
    assert disk["diagnostics"] == {"source": "invite-v3"}
    assert [op for op, _ in peer.calls] == ["membership-status", "invite-redeem"]

    resumed = service.join(
        target,
        ResumeReceipt(
            invite_id=invite["inviteId"],
            expected_stage="complete",
            announce=True,
        ),
        Op(operation_id="join-announce-1", deadline=15.0),
    )

    assert resumed.target == target
    assert resumed.invite_id == invite["inviteId"]
    assert resumed.operation_id == "redeem-" + invite["inviteId"]
    assert resumed.redeemed is False
    assert resumed.already_redeemed is True
    assert resumed.announced is True
    assert [op for op, _ in peer.calls] == [
        "membership-status",
        "invite-redeem",
        "membership-status",
        "member-announce",
    ]
    announce_params = peer.calls[-1][1]
    assert announce_params["tailnetId"] == "space-root"
    assert announce_params["operationId"] != "redeem-" + invite["inviteId"]
    assert announce_params["address"] == peer.local["address"]


def test_join_sub_space_bootstraps_root_tailnet_and_preserves_sub_target(
    tmp_path: Path,
) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-root")
    peer = authority.for_peer(owner="bob", device_id="node-b")
    sub_invite = _issue_invite(
        authority,
        tmp_path / "auth",
        tailnet_id="space-root",
        space_id="space-dept",
    )

    joiner_home = tmp_path / "bob"
    service = TailnetService(
        home=joiner_home,
        rpc=peer.membership_request,
        keys=peer.key_port(),
    )
    sub_target = service.bind(
        Scope(
            local_scope_id="space-dept",
            tailnet_id="space-root",
            owns_network=False,
            parent_scope_id="space-root",
        )
    )

    receipt = service.join(
        sub_target,
        RedeemInvite(invite=sub_invite, announce=True),
        Op(operation_id="join-sub-1", deadline=40.0),
    )

    assert receipt.target == sub_target
    assert receipt.target.owns_network is False
    assert receipt.target.local_scope_id == "space-dept"
    assert receipt.target.tailnet_id == "space-root"
    assert receipt.redeemed is True
    assert receipt.announced is True
    assert receipt.operation_id == "redeem-" + sub_invite["inviteId"]
    assert "node-b" in authority.tailnets["space-root"]["members"]
    assert receipt_path(joiner_home, "space-root").exists()
    assert not receipt_path(joiner_home, "space-dept").exists()


def test_join_interrupted_before_and_after_commit_recovers_with_stable_op_id(
    tmp_path: Path,
) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-root")
    peer = authority.for_peer(owner="bob", device_id="node-b")
    invite = _issue_invite(authority, tmp_path / "auth")

    joiner_home = tmp_path / "bob"
    service = TailnetService(
        home=joiner_home,
        rpc=peer.membership_request,
        keys=peer.key_port(),
    )
    target = service.bind(Scope(local_scope_id="space-root"))

    peer.fail_once["invite-redeem"] = "AUTHORITY_UNREACHABLE"
    with pytest.raises(TailnetError) as first_err:
        service.join(
            target,
            RedeemInvite(invite=invite),
            Op(operation_id="attempt-1"),
        )
    assert first_err.value.code == "AUTHORITY_UNREACHABLE"
    disk = json.loads(receipt_path(joiner_home, "space-root").read_text())
    assert disk["state"] == "pending"
    assert disk["lastError"]["code"] == "AUTHORITY_UNREACHABLE"
    assert disk["redemption"]["operationId"] == "redeem-" + invite["inviteId"]
    assert "node-b" not in authority.tailnets["space-root"]["members"]

    peer.drop_after_commit.add("invite-redeem")
    with pytest.raises(TailnetError) as second_err:
        service.join(
            target,
            ResumeReceipt(invite_id=invite["inviteId"], expected_stage="pending"),
            Op(operation_id="attempt-2"),
        )
    assert second_err.value.code == "AUTHORITY_UNREACHABLE"
    assert "node-b" in authority.tailnets["space-root"]["members"]
    assert json.loads(receipt_path(joiner_home, "space-root").read_text())["state"] == "pending"

    record_degraded_redemption(
        joiner_home,
        tailnet_id="space-root",
        invite_id=invite["inviteId"],
        code="AUTHORITY_UNREACHABLE",
        error="lost reply",
    )

    completed = service.join(
        target,
        ResumeReceipt(invite_id=invite["inviteId"], expected_stage="pending"),
        Op(operation_id="attempt-3"),
    )
    assert completed.redeemed is True
    assert completed.already_redeemed is False
    assert completed.operation_id == "redeem-" + invite["inviteId"]
    assert json.loads(receipt_path(joiner_home, "space-root").read_text())["state"] == "complete"
    assert read_degraded_redemption(joiner_home) is None

    redeem_calls = [params for op, params in peer.calls if op == "invite-redeem"]
    assert len(redeem_calls) == 3
    assert {params["operationId"] for params in redeem_calls} == {
        "redeem-" + invite["inviteId"]
    }

    idempotent = service.join(
        target,
        RedeemInvite(invite=invite),
        Op(operation_id="attempt-4"),
    )
    assert idempotent.redeemed is False
    assert idempotent.already_redeemed is True
    assert len([op for op, _ in peer.calls if op == "invite-redeem"]) == 3


def test_join_resume_receipt_validates_stage_ids_stale_code_and_store_loss(
    tmp_path: Path,
) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-root")
    peer = authority.for_peer(owner="bob", device_id="node-b")
    invite_old = _issue_invite(authority, tmp_path / "auth")
    invite_new = _issue_invite(authority, tmp_path / "auth")

    joiner_home = tmp_path / "bob"
    service = TailnetService(
        home=joiner_home,
        rpc=peer.membership_request,
        keys=peer.key_port(),
    )
    target = service.bind(Scope(local_scope_id="space-root"))

    with pytest.raises(TailnetError) as missing:
        service.join(target, ResumeReceipt(), Op(operation_id="resume-missing"))
    assert missing.value.code == "MEMBERSHIP_NOT_INITIALIZED"

    peer.fail_once["invite-redeem"] = "INVITE_EXPIRED"
    with pytest.raises(TailnetError) as expired:
        service.join(target, RedeemInvite(invite=invite_old), Op(operation_id="exp-1"))
    assert expired.value.code == "INVITE_EXPIRED"
    assert str(expired.value) == EXPIRED_REDEMPTION_TEXT

    calls_before = len(peer.calls)
    with pytest.raises(TailnetError) as stale_err:
        service.join(
            target,
            ResumeReceipt(invite_id=invite_old["inviteId"], expected_stage="pending"),
            Op(operation_id="resume-stale"),
        )
    assert stale_err.value.code == "INVITE_EXPIRED"
    assert str(stale_err.value) == EXPIRED_REDEMPTION_TEXT
    assert len(peer.calls) == calls_before

    with pytest.raises(TailnetError) as wrong_stage:
        service.join(
            target,
            ResumeReceipt(invite_id=invite_old["inviteId"], expected_stage="complete"),
            Op(operation_id="resume-wrong-stage"),
        )
    assert wrong_stage.value.code == "OPERATION_CONFLICT"

    with pytest.raises(TailnetError) as wrong_id:
        service.join(
            target,
            ResumeReceipt(invite_id="different-id"),
            Op(operation_id="resume-wrong-id"),
        )
    assert wrong_id.value.code == "OPERATION_CONFLICT"

    recovered = service.join(
        target,
        RedeemInvite(invite=invite_new),
        Op(operation_id="recover-fresh"),
    )
    assert recovered.redeemed is True
    assert recovered.invite_id == invite_new["inviteId"]

    with pytest.raises(TailnetError) as expected_pending:
        service.join(
            target,
            ResumeReceipt(invite_id=invite_new["inviteId"], expected_stage="pending"),
            Op(operation_id="resume-not-pending"),
        )
    assert expected_pending.value.code == "OPERATION_CONFLICT"

    del authority.tailnets["space-root"]["members"]["node-b"]
    with pytest.raises(TailnetError) as store_lost:
        service.join(
            target,
            ResumeReceipt(invite_id=invite_new["inviteId"], expected_stage="complete"),
            Op(operation_id="resume-store-lost"),
        )
    assert store_lost.value.code == "MEMBERSHIP_NOT_INITIALIZED"


def test_join_pin_mismatch_explicit_repin_and_errors(tmp_path: Path) -> None:
    auth_a = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    auth_a.seed("space-root")
    auth_b = StoreOnlySidecarDouble(owner="alice", device_id="node-a2")
    auth_b.seed("space-root")
    peer_a = auth_a.for_peer(owner="bob", device_id="node-b")

    invite_a = _issue_invite(auth_a, tmp_path / "auth-a")
    invite_b = _issue_invite(auth_b, tmp_path / "auth-b")

    joiner_home = tmp_path / "bob"
    service = TailnetService(
        home=joiner_home,
        rpc=peer_a.membership_request,
        keys=peer_a.key_port(),
    )
    target = service.bind(Scope(local_scope_id="space-root"))
    wrong_target = service.bind(Scope(local_scope_id="space-other"))

    with pytest.raises(TailnetError) as mismatch_target:
        service.join(wrong_target, RedeemInvite(invite=invite_a), Op(operation_id="bad-target"))
    assert mismatch_target.value.code == "BAD_REQUEST"

    service.join(target, RedeemInvite(invite=invite_a), Op(operation_id="join-a"))

    with pytest.raises(TailnetError) as pin_err:
        service.join(target, RedeemInvite(invite=invite_b), Op(operation_id="join-b"))
    assert pin_err.value.code == "AUTHORITY_PIN_MISMATCH"

    settings_file = joiner_home / "settings.json"
    settings_file.unlink()
    pin_authority(joiner_home, "space-root", invite_b["authority"])

    peer_b = auth_b.for_peer(owner="bob", device_id="node-b")
    peer_b.tailnets["space-root"]["members"]["node-b"] = dict(peer_b.local)
    service_b = TailnetService(
        home=joiner_home,
        rpc=peer_b.membership_request,
        keys=peer_b.key_port(),
    )
    rejoined = service_b.join(
        target,
        RedeemInvite(invite=invite_b),
        Op(operation_id="join-b-repinned"),
    )
    assert rejoined.redeemed is True
    assert rejoined.invite_id == invite_b["inviteId"]

    peer_c = auth_a.for_peer(owner="carol", device_id="node-c")
    service_c = TailnetService(
        home=tmp_path / "carol",
        rpc=peer_c.membership_request,
        keys=peer_c.key_port(),
    )
    with pytest.raises(TailnetError) as consumed:
        service_c.join(target, RedeemInvite(invite=invite_a), Op(operation_id="carol-consumed"))
    assert consumed.value.code == "INVITE_CONSUMED"


def test_join_shared_deadline_bounds_legs_and_stops_before_expired_announce(
    tmp_path: Path,
) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-root")
    peer = authority.for_peer(owner="bob", device_id="node-b")
    invite = _issue_invite(authority, tmp_path / "auth")

    clock = [0.0]

    def advance(op: str, _params: dict[str, Any], _timeout: float | None) -> None:
        if op == "invite-redeem":
            clock[0] += 106.0

    peer.on_call = advance
    service = TailnetService(
        home=tmp_path / "bob",
        rpc=peer.membership_request,
        keys=peer.key_port(),
        clock=lambda: clock[0],
    )
    target = service.bind(Scope(local_scope_id="space-root"))

    with pytest.raises(TailnetError) as timed_out:
        service.join(
            target,
            RedeemInvite(invite=invite, announce=True),
            Op(operation_id="join-budget-1", deadline=105.0),
        )
    assert timed_out.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
    assert timed_out.value.details == {
        "operation": "join",
        "leg": "member-announce",
        "budgetSeconds": 105.0,
    }
    assert [op for op, _ in peer.calls] == ["membership-status", "invite-redeem"]
    assert peer.timeouts == [("membership-status", 10.0), ("invite-redeem", 65.0)]
    assert json.loads(receipt_path(tmp_path / "bob", "space-root").read_text())["state"] == "complete"


def test_join_version_unsupported_payload_conflict_and_budget_edges(
    tmp_path: Path,
) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-root")
    peer = authority.for_peer(owner="bob", device_id="node-b")
    invite = _issue_invite(authority, tmp_path / "auth")
    legacy_invite = dict(invite, version=2)

    joiner_home = tmp_path / "bob"
    service = TailnetService(
        home=joiner_home,
        rpc=peer.membership_request,
        keys=peer.key_port(address=""),
    )
    target = service.bind(Scope(local_scope_id="space-root"))

    with pytest.raises(ValueError):
        service.join(
            target,
            RedeemInvite(invite=invite),
            Op(operation_id="neg", deadline=-1.0),
        )

    calls_before = len(peer.calls)
    with pytest.raises(TailnetError) as zero_budget:
        service.join(
            target,
            RedeemInvite(invite=invite),
            Op(operation_id="zero", deadline=0.0),
        )
    assert zero_budget.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
    assert len(peer.calls) == calls_before

    with pytest.raises(TailnetError) as unsupported:
        service.join(
            target,
            RedeemInvite(invite=legacy_invite),
            Op(operation_id="legacy-v2"),
        )
    assert unsupported.value.code == "INVITE_VERSION_UNSUPPORTED"

    with pytest.raises(TailnetError) as tampered:
        service.join(
            target,
            RedeemInvite(invite=dict(legacy_invite, token="tampered")),
            Op(operation_id="tampered-replay"),
        )
    assert tampered.value.code == "OPERATION_CONFLICT"

    calls_after_legacy = len(peer.calls)
    with pytest.raises(TailnetError) as stale_v2:
        service.join(
            target,
            ResumeReceipt(invite_id=legacy_invite["inviteId"]),
            Op(operation_id="resume-v2"),
        )
    assert stale_v2.value.code == "INVITE_VERSION_UNSUPPORTED"
    assert len(peer.calls) == calls_after_legacy

    fresh = _issue_invite(authority, tmp_path / "auth")
    with pytest.raises(TailnetError) as no_addr:
        service.join(
            target,
            RedeemInvite(invite=fresh, announce=True),
            Op(operation_id="no-address"),
        )
    assert no_addr.value.code == "AUTHORITY_UNREACHABLE"
    assert json.loads(receipt_path(joiner_home, "space-root").read_text())["state"] == "complete"

    pending_init_home = tmp_path / "pending-create"
    pending_init_path = receipt_path(pending_init_home, "space-root")
    pending_init_path.parent.mkdir(parents=True, exist_ok=True)
    pending_init_path.write_text(
        json.dumps(
            {
                "state": "pending",
                "params": {"operationId": "create-space-root", "tailnetId": "space-root"},
            }
        )
    )
    init_service = TailnetService(
        home=pending_init_home,
        rpc=peer.membership_request,
        keys=peer.key_port(),
    )
    with pytest.raises(TailnetError) as create_conflict:
        init_service.join(target, ResumeReceipt(), Op(operation_id="resume-create"))
    assert create_conflict.value.code == "OPERATION_CONFLICT"


@pytest.mark.parametrize("code", ["MEMBER_CONFLICT", "INVITE_WITHDRAWN", "INVITE_EXPIRED"])
def test_rejected_second_invite_preserves_completed_join(tmp_path: Path, code: str) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-root")
    peer = authority.for_peer(owner="bob", device_id="node-b")
    first = _issue_invite(authority, tmp_path / "auth")
    second = _issue_invite(authority, tmp_path / "auth")
    home = tmp_path / "bob"
    service = TailnetService(home=home, rpc=peer.membership_request, keys=peer.key_port())
    target = service.bind(Scope(local_scope_id="space-root"))
    service.join(target, RedeemInvite(invite=first), Op(operation_id="first"))
    path = receipt_path(home, "space-root")
    before = json.loads(path.read_text())
    assert before["state"] == "complete"

    peer.fail_once["invite-redeem"] = code
    with pytest.raises(TailnetError) as rejected:
        service.join(target, RedeemInvite(invite=second), Op(operation_id="second"))
    assert rejected.value.code == code
    assert json.loads(path.read_text()) == before
    with pytest.raises(TailnetError) as absent:
        service.join(target, ResumeReceipt(invite_id=second["inviteId"]), Op(operation_id="resume-second"))
    assert absent.value.code == "OPERATION_CONFLICT"
    original = service.join(target, ResumeReceipt(invite_id=first["inviteId"]), Op(operation_id="resume-first"))
    assert original.already_redeemed and not original.redeemed
