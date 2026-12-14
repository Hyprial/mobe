# Decision record (tailnet-module-unification slice 2, 2026-12-12):
# - Fail-first unit tests for internal immutable typed invite contracts
#   (InviteGrant, InviteReceipt, TailnetInvitePort, TailnetPort) and
#   TailnetService.invite over owning and inherited neutral Scope bindings.
# - Covers unbound and 3-field device-bound issuance (boundOwner, boundSubject,
#   boundClientPublic), strict all-three-or-none validation, unchanged v3
#   invitation envelope, stable operationId replay/conflict, and timeout/error
#   preservation.
"""Focused tests for unified tailnet invite port and service."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.services.tailnet import TailnetService
from mobe.core.runtime.ports import (
    InviteGrant,
    InviteReceipt,
    Op,
    Scope,
    TailnetError,
    TailnetInvitePort,
    TailnetPort,
)

from .support import StoreOnlySidecarDouble, synth_key


def _make_service(
    tmp_path: Path,
    sidecar: StoreOnlySidecarDouble,
) -> TailnetService:
    return TailnetService(
        home=tmp_path,
        rpc=sidecar.membership_request,
        keys=sidecar.key_port(),
    )


def test_runtime_ports_exports_invite_contracts() -> None:
    import mobe.core.runtime.ports as ports

    for name in (
        "InviteGrant",
        "InviteReceipt",
        "TailnetInvitePort",
        "TailnetPort",
    ):
        assert hasattr(ports, name)
        assert name in ports.__all__
    assert TailnetInvitePort in TailnetPort.__mro__
    assert hasattr(TailnetService, "invite")


def test_invite_grant_enforces_all_three_or_none_bound_fields() -> None:
    client_key = synth_key("derived-bob")

    unbound = InviteGrant(space_id="space-root", expires_at_ms=1_800_000_000_000)
    assert unbound.bound_owner is None
    assert unbound.bound_subject is None
    assert unbound.bound_client_public is None
    assert unbound.is_bound is False

    bound = InviteGrant(
        space_id="space-root",
        expires_at_ms=1_800_000_000_000,
        bound_owner="bob",
        bound_subject="sub-bob-1",
        bound_client_public=client_key,
    )
    assert bound.bound_client_public == client_key
    assert bound.is_bound is True

    with pytest.raises(TypeError):
        InviteGrant(
            space_id="space-root",
            expires_at_ms=1_800_000_000_000,
            bound_owner="bob",
            bound_subject="sub-bob-1",
            bound_client_public=client_key,
            bound_master_public=synth_key("unused-master"),
        )

    partial_cases = [
        {"bound_owner": "bob"},
        {"bound_subject": "sub-bob-1"},
        {"bound_client_public": client_key},
        {"bound_owner": "bob", "bound_subject": "sub-bob-1"},
        {"bound_owner": "bob", "bound_client_public": client_key},
        {"bound_subject": "sub-bob-1", "bound_client_public": client_key},
    ]
    for kwargs in partial_cases:
        with pytest.raises(ValueError):
            InviteGrant(
                space_id="space-root",
                expires_at_ms=1_800_000_000_000,
                **kwargs,
            )


def test_invite_root_unbound_returns_immutable_v3_receipt_and_replays_stably(
    tmp_path: Path,
) -> None:
    sidecar = StoreOnlySidecarDouble()
    sidecar.seed("space-root")
    service = _make_service(tmp_path, sidecar)
    target = service.bind(Scope(local_scope_id="space-root"))
    expires_at = sidecar.now_ms + 600_000
    grant = InviteGrant(space_id="space-root", expires_at_ms=expires_at)
    op = Op(operation_id="invite-op-root-1", deadline=4.5)

    receipt = service.invite(target, grant, op)

    assert isinstance(receipt, InviteReceipt)
    assert receipt.target == target
    assert receipt.operation_id == "invite-op-root-1"
    assert receipt.space_id == "space-root"
    assert receipt.expires_at_ms == expires_at
    assert receipt.bound is False

    wire_op, wire_params = sidecar.calls[-1]
    assert wire_op == "invite-create"
    assert wire_params == {
        "operationId": "invite-op-root-1",
        "tailnetId": "space-root",
        "spaceId": "space-root",
        "expiresAtMs": expires_at,
    }
    assert sidecar.timeouts[-1] == ("invite-create", 4.5)

    as_dict = receipt.to_dict()
    assert set(as_dict) == {"invite"}
    assert set(as_dict["invite"]) == {
        "version",
        "tailnetId",
        "authority",
        "inviteId",
        "token",
        "expiresAtMs",
    }
    assert as_dict["invite"]["version"] == 3
    assert as_dict["invite"]["tailnetId"] == "space-root"
    assert as_dict["invite"]["inviteId"] == receipt.invite_id

    as_dict["invite"]["token"] = "mutated"
    assert receipt.invite["token"] != "mutated"
    frozen_invite: Any = receipt.invite
    with pytest.raises(TypeError):
        frozen_invite["token"] = "mutated"

    replayed = service.invite(target, grant, op)
    assert replayed == receipt

    different_grant = InviteGrant(space_id="space-root", expires_at_ms=expires_at + 1000)
    with pytest.raises(TailnetError) as conflict:
        service.invite(target, different_grant, op)
    assert conflict.value.code == "OPERATION_CONFLICT"


def test_invite_inherited_sub_binding_selects_root_tailnet_and_local_scope(
    tmp_path: Path,
) -> None:
    sidecar = StoreOnlySidecarDouble()
    sidecar.seed("space-root")
    service = _make_service(tmp_path, sidecar)
    sub_target = service.bind(
        Scope(
            local_scope_id="space-team",
            tailnet_id="space-root",
            owns_network=False,
            parent_scope_id="space-dept",
        )
    )
    expires_at = sidecar.now_ms + 300_000
    grant = InviteGrant(space_id="space-team", expires_at_ms=expires_at)

    receipt = service.invite(sub_target, grant, Op(operation_id="invite-op-sub-1"))

    assert sidecar.timeouts[-1] == ("invite-create", 10.0)
    assert receipt.target == sub_target
    assert receipt.space_id == "space-team"
    assert receipt.invite["tailnetId"] == "space-root"
    wire_op, wire_params = sidecar.calls[-1]
    assert wire_op == "invite-create"
    assert wire_params["tailnetId"] == "space-root"
    assert wire_params["spaceId"] == "space-team"

    wrong_scope = InviteGrant(space_id="space-root", expires_at_ms=expires_at)
    with pytest.raises(TailnetError) as mismatch:
        service.invite(sub_target, wrong_scope, Op(operation_id="invite-op-sub-bad"))
    assert mismatch.value.code == "BAD_REQUEST"


def test_invite_bound_sends_three_binding_fields_and_keeps_v3_envelope_unchanged(
    tmp_path: Path,
) -> None:
    sidecar = StoreOnlySidecarDouble()
    sidecar.seed("space-root")
    service = _make_service(tmp_path, sidecar)
    target = service.bind(Scope(local_scope_id="space-root"))
    expires_at = sidecar.now_ms + 600_000
    client_key = synth_key("derived-bob")
    grant = InviteGrant(
        space_id="space-root",
        expires_at_ms=expires_at,
        bound_owner="bob-中文",
        bound_subject="sub-bob-1",
        bound_client_public=client_key,
    )
    op = Op(operation_id="invite-op-bound-1", deadline=999.0)

    receipt = service.invite(target, grant, op)

    assert receipt.bound is True
    assert sidecar.timeouts[-1] == ("invite-create", 10.0)
    wire_op, wire_params = sidecar.calls[-1]
    assert wire_op == "invite-create"
    assert wire_params == {
        "operationId": "invite-op-bound-1",
        "tailnetId": "space-root",
        "spaceId": "space-root",
        "expiresAtMs": expires_at,
        "boundOwner": "bob-中文",
        "boundSubject": "sub-bob-1",
        "boundClientPublic": client_key,
    }
    assert "boundMasterPublic" not in wire_params
    assert set(receipt.to_dict()["invite"]) == {
        "version",
        "tailnetId",
        "authority",
        "inviteId",
        "token",
        "expiresAtMs",
    }

    replayed = service.invite(target, grant, op)
    assert replayed == receipt

    swapped_client = InviteGrant(
        space_id="space-root",
        expires_at_ms=expires_at,
        bound_owner="bob-中文",
        bound_subject="sub-bob-1",
        bound_client_public=synth_key("derived-other"),
    )
    with pytest.raises(TailnetError) as conflict:
        service.invite(target, swapped_client, op)
    assert conflict.value.code == "OPERATION_CONFLICT"


@pytest.mark.parametrize(
    "bad_grant_kwargs",
    [
        {"space_id": "space-root", "expires_at_ms": 0},
        {"space_id": "space-root", "expires_at_ms": -5},
        {"space_id": "space-root", "expires_at_ms": True},
        {
            "space_id": "space-root",
            "expires_at_ms": 1_800_000_000_000,
            "bound_owner": "",
            "bound_subject": "sub-bob",
            "bound_client_public": synth_key("c1"),
        },
        {
            "space_id": "space-root",
            "expires_at_ms": 1_800_000_000_000,
            "bound_owner": "bob",
            "bound_subject": "user:sub-bob",
            "bound_client_public": synth_key("c1"),
        },
        {
            "space_id": "space-root",
            "expires_at_ms": 1_800_000_000_000,
            "bound_owner": "bob",
            "bound_subject": "sub-bob",
            "bound_client_public": "not-a-nodekey",
        },
        {
            "space_id": "space-root",
            "expires_at_ms": 1_800_000_000_000,
            "bound_owner": "bob",
            "bound_subject": "sub-bob",
            "bound_client_public": "nodekey:" + "0" * 64,
        },
    ],
)
def test_invite_rejects_invalid_grant_before_sidecar_call(
    tmp_path: Path,
    bad_grant_kwargs: dict[str, Any],
) -> None:
    calls: list[str] = []

    def fail_rpc(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        calls.append(op)
        raise AssertionError("invalid grant must not reach sidecar")

    service = TailnetService(home=tmp_path, rpc=fail_rpc)
    target = service.bind(Scope(local_scope_id="space-root"))
    grant = InviteGrant(**bad_grant_kwargs)

    with pytest.raises(TailnetError) as err:
        service.invite(target, grant, Op(operation_id="invite-bad-1"))
    assert err.value.code == "BAD_REQUEST"
    assert calls == []


def test_invite_preserves_authority_required_unavailable_and_neutral_owning_binding(
    tmp_path: Path,
) -> None:
    authority = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    authority.seed("space-root")
    member = authority.for_peer(owner="bob", device_id="node-b")
    member_service = _make_service(tmp_path / "member", member)
    target = member_service.bind(Scope(local_scope_id="space-root"))
    grant = InviteGrant(space_id="space-root", expires_at_ms=authority.now_ms + 60_000)

    with pytest.raises(TailnetError) as auth_err:
        member_service.invite(target, grant, Op(operation_id="invite-member-refused"))
    assert auth_err.value.code == "AUTHORITY_REQUIRED"

    unavailable_service = TailnetService(home=tmp_path / "none", get_supervisor=lambda: None)
    with pytest.raises(TailnetError) as unavail:
        unavailable_service.invite(target, grant, Op(operation_id="invite-unavail"))
    assert unavail.value.code == "MEMBERSHIP_NOT_INITIALIZED"

    neutral_target = member_service.bind(Scope(local_scope_id="space-neutral"))
    authority.seed(neutral_target.tailnet_id)
    auth_service = _make_service(tmp_path / "auth", authority)
    neutral_grant = InviteGrant(
        space_id=neutral_target.local_scope_id,
        expires_at_ms=authority.now_ms + 60_000,
    )
    neutral_receipt = auth_service.invite(
        neutral_target,
        neutral_grant,
        Op(operation_id="invite-neutral-1"),
    )
    assert neutral_receipt.target == neutral_target
    assert neutral_receipt.invite["tailnetId"] == neutral_target.tailnet_id


def test_invite_validates_operation_id_and_sidecar_response(tmp_path: Path) -> None:
    def bad_response_rpc(
        _op: str, _params: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        return {"invite": {"version": 2, "tailnetId": "space-root"}}

    service = TailnetService(home=tmp_path, rpc=bad_response_rpc)
    target = service.bind(Scope(local_scope_id="space-root"))
    grant = InviteGrant(space_id="space-root", expires_at_ms=1_800_000_000_000)

    with pytest.raises(ValueError):
        service.invite(target, grant, Op(operation_id=""))
    with pytest.raises(ValueError):
        service.invite(target, grant, Op(operation_id=" padded "))
    with pytest.raises(TailnetError) as too_long:
        service.invite(target, grant, Op(operation_id="x" * 129))
    assert too_long.value.code == "BAD_REQUEST"

    with pytest.raises(TailnetError) as malformed:
        service.invite(target, grant, Op(operation_id="invite-malformed"))
    assert malformed.value.code == "BAD_REQUEST"

    def wrong_tailnet_rpc(
        _op: str, _params: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        return {
            "invite": {
                "version": 3,
                "tailnetId": "space-other",
                "authority": {"deviceId": "node-a"},
                "inviteId": "inv-1",
                "token": "tok-1",
                "expiresAtMs": 1_800_000_000_000,
            }
        }

    mismatch_service = TailnetService(home=tmp_path, rpc=wrong_tailnet_rpc)
    with pytest.raises(TailnetError) as wrong_tid:
        mismatch_service.invite(target, grant, Op(operation_id="invite-wrong-tid"))
    assert wrong_tid.value.code == "INVITE_INVALID"
