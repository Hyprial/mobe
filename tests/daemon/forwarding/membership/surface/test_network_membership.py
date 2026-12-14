"""Focused tests for the internal network membership surface (slice 2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.services.forwarding.membership import (
    AttachReceipt,
    attach,
)
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.edge.services.tailnet import TailnetService, bind
from mobe.core.runtime.ports import (
    Binding,
    ConfirmedDevices,
    JoinReceipt,
    LeaveReceipt,
    LocalReferences,
    Op,
    RedeemInvite,
    RevokeReceipt,
    RevokeRequest,
    Scope,
)
from tests.support.tailnet_membership import confirmation


def _sample_invite(tailnet_id: str = "space-root", invite_id: str = "inv-1") -> dict[str, Any]:
    return {
        "inviteId": invite_id,
        "tailnetId": tailnet_id,
        "authority": {
            "owner": "alice",
            "deviceId": "node-a",
            "masterPublic": "nodekey:master-a",
            "serverPublic": "nodekey:server-a",
            "address": "100.64.0.1:41641",
            "controlPort": 41642,
        },
        "expiresAtMs": 9_999_999_999_000,
    }


def test_bind_owning_and_inherited_scope_targets() -> None:
    root = bind(Scope(local_scope_id="space-root"))
    assert root == Binding(
        local_scope_id="space-root",
        network_owner_id="space-root",
        tailnet_id="space-root",
        owns_network=True,
    )
    assert root.to_dict() == {
        "localScopeId": "space-root",
        "networkOwnerId": "space-root",
        "tailnetId": "space-root",
        "ownsNetwork": True,
    }
    assert "kind" not in root.to_dict()

    sub = bind(
        Scope(
            local_scope_id="space-dept",
            tailnet_id="space-root",
            owns_network=False,
            parent_scope_id="space-root",
        )
    )
    assert sub == Binding(
        local_scope_id="space-dept",
        network_owner_id="space-root",
        tailnet_id="space-root",
        owns_network=False,
    )

    grandchild = bind(
        Scope(
            local_scope_id="space-team",
            tailnet_id="space-root",
            owns_network=False,
            parent_scope_id="space-dept",
        )
    )
    assert grandchild == Binding(
        local_scope_id="space-team",
        network_owner_id="space-root",
        tailnet_id="space-root",
        owns_network=False,
    )


@pytest.mark.parametrize(
    "scope",
    [
        Scope(local_scope_id=""),
        Scope(local_scope_id="space-root", tailnet_id="space-other", owns_network=True),
        Scope(local_scope_id="space-root", parent_scope_id="space-parent", owns_network=True),
        Scope(local_scope_id="space-child", tailnet_id=None, owns_network=False),
        Scope(local_scope_id="space-child", tailnet_id="", owns_network=False),
        Scope(local_scope_id="", tailnet_id="space-root", owns_network=False),
        Scope(local_scope_id="space-child", tailnet_id="space-child", owns_network=False),
        Scope(local_scope_id="space-child", tailnet_id="space-root", owns_network=False, parent_scope_id="space-child"),
    ],
)
def test_bind_rejects_invalid_descriptors(scope: Any) -> None:
    with pytest.raises(ValueError):
        bind(scope)


def test_attach_receipt_flags_reflect_peer_connect_only_and_idle_work() -> None:
    mapped: list[tuple[str, str]] = []
    redials: list[str] = []
    target = bind(Scope(local_scope_id="space-root"))

    peer_only = attach(
        target,
        peers=lambda _tid: {"peer-b": "addr-b", "peer-a": "addr-a"},
        map_peer=lambda peer, addr: mapped.append((peer, addr)),
        redial=lambda: redials.append("redial"),
    )
    assert peer_only == AttachReceipt(
        target=target,
        mapped_peers=("peer-a", "peer-b"),
        redialed=True,
    )
    assert mapped == [("peer-a", "addr-a"), ("peer-b", "addr-b")]
    assert redials == ["redial"]

    idle = attach(target)
    assert idle == AttachReceipt(
        target=target,
        mapped_peers=(),
        redialed=False,
    )


def test_join_rejects_mismatched_invite_tailnet_before_rpc(tmp_path: Path) -> None:
    tailnet = TailnetService(
        home=tmp_path,
        rpc=lambda _op, _params: pytest.fail("rpc must not run on tailnet mismatch"),
    )
    with pytest.raises(ForwardingSidecarError) as caught:
        tailnet.join(
            bind(Scope(local_scope_id="space-root")),
            RedeemInvite(invite=_sample_invite("space-other")),
            Op(operation_id="attach-mismatch"),
        )
    assert caught.value.code == "BAD_REQUEST"


def test_attach_uses_inherited_tailnet_and_leaves_incomplete_non_owning_target_idle() -> None:
    sub = bind(
        Scope(
            local_scope_id="space-dept",
            tailnet_id="space-root",
            owns_network=False,
            parent_scope_id="space-root",
        )
    )
    events = []
    receipt = attach(
        sub,
        peers=lambda tid: {"peer-a": f"addr-{tid}"},
        map_peer=lambda peer, addr: events.append(("map", peer, addr)),
        redial=lambda: events.append(("redial",)),
    )
    assert receipt == AttachReceipt(target=sub, mapped_peers=("peer-a",), redialed=True)
    assert events == [("map", "peer-a", "addr-space-root"), ("redial",)]

    incomplete = Binding(
        local_scope_id="space-orphan",
        network_owner_id="",
        tailnet_id="",
        owns_network=False,
    )
    assert attach(
        incomplete,
        peers=lambda _tid: pytest.fail("no-op target must not read peers"),
        map_peer=lambda _peer, _addr: pytest.fail("no-op target must not map peers"),
        redial=lambda: pytest.fail("no-op target must not redial"),
    ) == AttachReceipt(target=incomplete)


def test_leave_port_root_forgets_left_and_clears_local_state(tmp_path: Path) -> None:
    events: list[tuple[Any, ...]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        events.append(("rpc", op, dict(params)))
        return {"tailnetId": params["tailnetId"], "forgotten": True}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = bind(Scope(local_scope_id="space-root"))
    receipt = service.leave(
        target,
        "local",
        LocalReferences(other_tailnet_ids=("space-other",)),
        Op(operation_id="op-leave-1"),
        clear_local_state=True,
    )

    assert receipt == LeaveReceipt(
        target=target,
        operation_id="op-leave-1",
        reason="local",
        tailnet_unchanged=False,
        tailnet_forgotten=True,
        absent=False,
        cleared_local_state=True,
        result={"tailnetId": "space-root", "forgotten": True},
    )
    assert events == [
        (
            "rpc",
            "tailnet-forget",
            {"operationId": "op-leave-1", "tailnetId": "space-root", "left": True},
        ),
    ]


def test_leave_port_treats_missing_tailnet_as_absent_and_propagates_authority_refusal(
    tmp_path: Path,
) -> None:
    target = bind(Scope(local_scope_id="space-root"))

    def missing_rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        raise ForwardingSidecarError("absent", code="MEMBERSHIP_NOT_INITIALIZED")

    receipt = TailnetService(home=tmp_path, rpc=missing_rpc).leave(
        target,
        "local",
        LocalReferences(),
        Op(operation_id="op-absent"),
    )
    assert receipt == LeaveReceipt(
        target=target,
        operation_id="op-absent",
        reason="local",
        tailnet_unchanged=False,
        tailnet_forgotten=True,
        absent=True,
        cleared_local_state=True,
        result={"tailnetId": "space-root", "forgotten": True, "absent": True},
    )

    def refused_rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        raise ForwardingSidecarError("authority refused", code="LAST_AUTHORITY_REFUSED")

    with pytest.raises(ForwardingSidecarError) as caught:
        TailnetService(home=tmp_path, rpc=refused_rpc).leave(
            target,
            "local",
            LocalReferences(),
            Op(operation_id="op-auth"),
        )
    assert caught.value.code == "LAST_AUTHORITY_REFUSED"


@pytest.mark.parametrize(
    ("target", "other_tailnets"),
    [
        (bind(Scope(local_scope_id="space-root")), ("space-root",)),
        (
            bind(
                Scope(
                    local_scope_id="space-dept",
                    tailnet_id="space-root",
                    owns_network=False,
                    parent_scope_id="space-root",
                )
            ),
            (),
        ),
        (
            Binding(
                local_scope_id="space-orphan",
                network_owner_id="",
                tailnet_id="",
                owns_network=False,
            ),
            (),
        ),
    ],
)
def test_leave_port_is_noop_when_shared_or_inherited_scope(
    tmp_path: Path, target: Binding, other_tailnets: tuple[str, ...]
) -> None:
    receipt = TailnetService(
        home=tmp_path,
        rpc=lambda _op, _params: pytest.fail("no-op leave must not call rpc"),
    ).leave(
        target,
        "local",
        LocalReferences(other_tailnet_ids=other_tailnets),
        Op(operation_id="op-noop"),
    )
    assert receipt == LeaveReceipt(
        target=target,
        operation_id="op-noop",
        reason="local",
        tailnet_unchanged=True,
        tailnet_forgotten=False,
        absent=False,
        cleared_local_state=False,
        result=None,
    )


def test_revoke_devices_root_single_multi_and_empty_noop(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((op, dict(params)))
        return {"revision": 4, "propagation": "lease-bounded"}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = bind(Scope(local_scope_id="space-root"))
    one = service.revoke_devices(
        target,
        ConfirmedDevices(
            device_ids=("dev-1",),
            expected_revision=3,
            authority_device_id="local",
            target_identity_digests={"dev-1": "d1"},
            target_key_digests=("k1",),
        ),
        Op(operation_id="op-rev-1"),
    )
    assert one == RevokeReceipt(
        target=target,
        operation_id="op-rev-1",
        owner="",
        phase="complete",
        confirmed=True,
        device_ids=("dev-1",),
        expected_revision=3,
        authority_device_id="local",
        role="authority",
        reason="operator-removal",
        tailnet_unchanged=False,
        target_identity_digests={"dev-1": "d1"},
        target_key_digests=("k1",),
        result={"revision": 4, "propagation": "lease-bounded"},
    )
    assert calls[-1] == (
        "member-revoke",
        {
            "operationId": "op-rev-1",
            "tailnetId": "space-root",
            "deviceIds": ["dev-1"],
            "expectedRevision": 3,
            "reason": "operator-removal",
            "confirmed": True,
        },
    )

    many = service.revoke_devices(
        target,
        ConfirmedDevices(
            device_ids=("dev-1", "dev-2"),
            expected_revision=4,
            authority_device_id="local",
            target_identity_digests={"dev-1": "d1", "dev-2": "d2"},
            target_key_digests=("k1", "k2"),
            reason="self-leave",
        ),
        Op(operation_id="op-rev-2"),
    )
    assert many.device_ids == ("dev-1", "dev-2")
    assert calls[-1][1]["deviceIds"] == ["dev-1", "dev-2"]
    assert calls[-1][1]["reason"] == "self-leave"

    empty = service.revoke_devices(
        target,
        ConfirmedDevices(
            device_ids=(),
            expected_revision=4,
            authority_device_id="local",
            target_identity_digests={},
            target_key_digests=(),
        ),
        Op(operation_id="op-empty"),
    )
    assert empty.tailnet_unchanged is True
    assert empty.device_ids == ()
    assert empty.result is None
    assert len(calls) == 2


def test_revoke_devices_is_noop_for_inherited_scope(tmp_path: Path) -> None:
    target = bind(
        Scope(
            local_scope_id="space-dept",
            tailnet_id="space-root",
            owns_network=False,
            parent_scope_id="space-root",
        )
    )
    receipt = TailnetService(
        home=tmp_path,
        rpc=lambda _op, _params: pytest.fail("no-op revoke must not call rpc"),
    ).revoke_devices(
        target,
        ConfirmedDevices(
            device_ids=("dev-1",),
            expected_revision=1,
            authority_device_id="local",
            target_identity_digests={"dev-1": "d1"},
            target_key_digests=("k1",),
        ),
        Op(operation_id="op-sub"),
    )
    assert receipt.tailnet_unchanged is True
    assert receipt.device_ids == ()
    assert receipt.result is None


def test_revoke_journal_routes_member_revoke_through_tailnet_port(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append(op)
        if op == "membership-status":
            return {
                "tailnets": [
                    {
                        "tailnetId": "space-root",
                        "revision": 2,
                        "role": "authority",
                        "authorityDeviceId": "local",
                        "members": [
                            {
                                "owner": "bob",
                                "deviceId": "b1",
                                "state": "active",
                                "masterPublic": "m-b1",
                                "serverPublic": "s-b1",
                            }
                        ],
                    }
                ]
            }
        assert op == "member-revoke"
        return {"revision": 3, "propagation": "lease-bounded"}

    service = TailnetService(home=tmp_path, rpc=rpc)
    target = service.bind(Scope(local_scope_id="space-root"))
    preview = service.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=False,
        operation_id=None,
        device_ids=None,
        seat_snapshot=None,
        local_device="local",
        operator="local",
    )
    prepared = service.prepare_revoke(
        target,
        RevokeRequest(owner="bob"),
        confirmed=True,
        operation_id=preview.operation_id,
        device_ids=preview.device_ids,
        seat_snapshot=None,
        local_device="local",
        operator="local",
    )
    assert prepared.phase == "orgfs-pending"
    calls.append("orgfs")
    result = service.commit_revoke(
        target,
        prepared,
        upper_receipt="committed",
        local_device="local",
        operator="local",
    )

    assert result.phase == "complete"
    assert calls == ["membership-status", "membership-status", "orgfs", "member-revoke"]
    assert result.operation_id == preview.operation_id
    assert result.device_ids == ("b1",)


def _seed_home(home: Path) -> Path:
    from mobe.core.domain.cells.kinds.user.device import DeviceRecord, write_device_record
    from tests.daemon.org.network.test_org_network_service import NODE_ID, OWNER
    from tests.support.tailnet_membership import key

    write_device_record(
        home,
        DeviceRecord(
            device_id=NODE_ID,
            owner=OWNER,
            server_public=key("server-node-a"),
            client_public=key("client-node-a"),
        ),
    )
    return home


def _freeze_invite_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime, tzinfo

    from tests.daemon.org.network.test_org_network_service import TEST_NOW

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            if tz is None:
                return TEST_NOW.replace(tzinfo=None)
            return TEST_NOW.astimezone(tz)

    monkeypatch.setattr(
        "mobe.core.domain.cells.kinds.org.org_directory.invite.datetime", FrozenDateTime
    )


def test_org_join_routes_network_steps_through_attach_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.domain.cells.kinds.org.network import tailnet as tailnet_module
    from tests.daemon.org.network.test_org_network_service import (
        FakeFs,
        Recorder,
        _create_org_spaces,
        _invite_link,
        _service,
    )

    _seed_home(tmp_path)
    _freeze_invite_clock(monkeypatch)
    fs = FakeFs()
    _create_org_spaces(fs)
    recorder = Recorder()
    service = _service(fs, tmp_path, recorder=recorder)

    join_calls: list[tuple[Binding, bool, bool]] = []
    real_join = service._tailnet.join

    def spy_join(target: Binding, entry: Any, op: Op) -> JoinReceipt:
        receipt = real_join(target, entry, op)
        join_calls.append((target, receipt.redeemed, receipt.announced))
        return receipt

    monkeypatch.setattr(service._tailnet, "join", spy_join)

    attach_calls: list[tuple[Binding, bool]] = []
    real_attach = tailnet_module.attach

    def spy_attach(target: Binding, **kwargs: Any) -> AttachReceipt:
        receipt = real_attach(target, **kwargs)
        attach_calls.append((target, receipt.redialed))
        return receipt

    monkeypatch.setattr(tailnet_module, "attach", spy_attach)

    result = service.join(_invite_link())
    assert [step["kind"] for step in result["steps"]] == [
        "connect-inviter",
        "join-org",
        "register-device",
        "connect-members",
    ]
    expected_target = bind(Scope(local_scope_id="space-group-acme"))
    assert join_calls == [(expected_target, True, False)]
    assert attach_calls == [
        (expected_target, True),
        (expected_target, True),
    ]
    assert [op for op, _ in fs.membership_sidecar.calls][:3] == [
        "membership-status",
        "invite-redeem",
        "member-announce",
    ]


def test_org_request_approved_join_routes_through_attach_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace
    from datetime import UTC, datetime
    from types import SimpleNamespace
    import time

    from mobe.core.domain.cells.kinds.org.network import tailnet as tailnet_module
    from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2, encode_address_v2
    from mobe.core.domain.cells.kinds.org.network.request.requester import MailboxRequester
    from mobe.identity import decode_invite, encode_invite
    from tests.daemon.org.network.test_org_network_service import (
        FakeFs,
        Recorder,
        _create_org_spaces,
        _invite_link,
        _service,
    )
    from tests.support.tailnet_membership import key

    _seed_home(tmp_path)
    fs = FakeFs()
    org_id = "12345678-1234-4234-8234-123456789abc"
    _create_org_spaces(fs, space_id=org_id)
    service = _service(fs, tmp_path, recorder=Recorder())
    _freeze_invite_clock(monkeypatch)
    base_parsed = decode_invite(_invite_link(space_id=org_id))
    monkeypatch.undo()
    future_ms = int((time.time() + 3600) * 1000)
    future_iso = datetime.fromtimestamp(future_ms / 1000, UTC).isoformat().replace("+00:00", "Z")
    future_tailnet = dict(base_parsed.tailnet, expiresAtMs=future_ms)
    fs.membership_sidecar.tailnets[base_parsed.space_id]["invites"][future_tailnet["inviteId"]] = {
        "invite": future_tailnet,
        "deviceId": "",
        "spaceId": base_parsed.space_id,
    }
    parsed = replace(
        base_parsed,
        expires_at=future_iso,
        tailnet=future_tailnet,
    )
    invite_text = encode_invite(parsed)
    authority_server_public = parsed.tailnet["authority"]["serverPublic"]
    address_text = encode_address_v2(
        OrgAddressV2(
            issuer="https://auth.example",
            mailbox_id="mbx-1",
            org_id=parsed.space_id,
            authority_server_public=authority_server_public,
        )
    )

    join_targets: list[Binding] = []
    real_join = service._tailnet.join

    def spy_join(target: Binding, entry: Any, op: Op) -> JoinReceipt:
        join_targets.append(target)
        return real_join(target, entry, op)

    monkeypatch.setattr(service._tailnet, "join", spy_join)

    attach_targets: list[Binding] = []
    real_attach = tailnet_module.attach

    def spy_attach(target: Binding, **kwargs: Any) -> AttachReceipt:
        attach_targets.append(target)
        return real_attach(target, **kwargs)

    monkeypatch.setattr(tailnet_module, "attach", spy_attach)

    mailbox = SimpleNamespace(
        post_request=lambda mailbox_id, **kwargs: SimpleNamespace(
            mailbox_id=mailbox_id, request_id="req-1"
        ),
        read_request=lambda mailbox_id, request_id, **kwargs: SimpleNamespace(
            mailbox_id=mailbox_id,
            request_id=request_id,
            status="replied",
            decision="approved",
            reply_ciphertext="sealed-reply",
            expires_at_ms=future_ms + 60_000,
        ),
    )
    requester = MailboxRequester(
        home=tmp_path,
        mailbox=mailbox,
        principal=lambda: ("https://auth.example", "u.alice", "alice", 1),
        derive_key=lambda server_public, **kwargs: key("derived-1"),
        open_reply=lambda **kwargs: {
            "payload": invite_text,
            "expiresAtMs": future_ms + 60_000,
        },
        join=service.join,
    )

    result = requester.request(address_text)
    assert result["org"] == parsed.org
    assert join_targets == [bind(Scope(local_scope_id=parsed.space_id))]
    assert attach_targets == [
        bind(Scope(local_scope_id=parsed.space_id)),
        bind(Scope(local_scope_id=parsed.space_id)),
    ]


def test_sub_org_operator_remove_resolves_sub_target_and_never_revokes_root_tailnet(
    tmp_path: Path,
) -> None:
    import json

    from tests.daemon.org.network.test_org_network_service import (
        FakeFs,
        NODE_ID,
        OWNER,
        Recorder,
        _create_org_spaces,
        _service,
    )

    _seed_home(tmp_path)
    fs = FakeFs()
    _create_org_spaces(fs, org="group-root")
    _create_org_spaces(fs, org="group-dept")
    fs.membership_sidecar.tailnets["space-group-root"]["authority"]["deviceId"] = NODE_ID
    fs.membership_sidecar.tailnets["space-group-root"]["role"] = "authority"
    fs.docs[("space-group-dept", "directory/org.json")] = json.dumps(
        {
            "state": "active",
            "parent": "group-root",
            "parentSpaceId": "space-group-root",
            "tailnetId": "space-group-root",
        }
    )
    fs.invite("space-group-dept", "user:bob", "rw")
    fs.invite("space-group-dept-acl", "user:bob", "ro")

    service = _service(fs, tmp_path, recorder=Recorder())
    target = service._resolve_membership_target("group-dept", space_id="space-group-dept")
    assert target == Binding(
        local_scope_id="space-group-dept",
        network_owner_id="space-group-root",
        tailnet_id="space-group-root",
        owns_network=False,
    )

    preview = service.remove("group-dept", "user:bob")
    assert preview["phase"] == "pending-confirmation"
    assert preview["tailnetId"] == "space-group-root"
    assert preview["tailnetUnchanged"] is True

    done = service.remove("group-dept", "user:bob", confirmed=True, **confirmation(preview))
    assert done["phase"] == "complete"
    assert done["tailnetId"] == "space-group-root"
    assert done["tailnetUnchanged"] is True
    assert not any(op == "member-revoke" for op, _ in fs.membership_sidecar.calls)
    assert OWNER == "owner@example"


@pytest.mark.parametrize("mode", ["missing-parent-non-authority", "missing-parent-upper-only", "self-cycle-upper-only"])
def test_legacy_sub_org_remove_reaches_authority_check_without_value_error_or_revoke(
    tmp_path: Path, mode: str
) -> None:
    import json

    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
    from tests.daemon.org.network.test_org_network_service import (
        FakeFs,
        NODE_ID,
        Recorder,
        _create_org_spaces,
        _service,
    )

    _seed_home(tmp_path)
    fs = FakeFs()
    if mode == "self-cycle-upper-only":
        _create_org_spaces(fs, org="group-self")
        fs.docs[("space-group-self", "directory/org.json")] = json.dumps(
            {"state": "active", "parent": "group-self"}
        )
        org = "group-self"
        space_id = "space-group-self"
        acl_id = "space-group-self-acl"
        fs.membership_sidecar.tailnets[space_id]["authority"]["deviceId"] = NODE_ID
        fs.membership_sidecar.tailnets[space_id]["role"] = "authority"
    else:
        _create_org_spaces(fs, org="group-orphan")
        fs.docs[("space-group-orphan", "directory/org.json")] = json.dumps(
            {"state": "active", "parent": "group-missing"}
        )
        org = "group-orphan"
        space_id = "space-group-orphan"
        acl_id = "space-group-orphan-acl"
        if mode == "missing-parent-non-authority":
            fs.membership_sidecar.tailnets[space_id]["role"] = "member"
        else:
            del fs.membership_sidecar.tailnets[space_id]

    fs.invite(space_id, "user:bob", "rw")
    fs.invite(acl_id, "user:bob", "ro")
    service = _service(fs, tmp_path, recorder=Recorder())

    if mode == "missing-parent-non-authority":
        with pytest.raises(OrgNetworkError) as caught:
            service.remove(org, "user:bob")
        assert caught.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    else:
        preview = service.remove(org, "user:bob")
        assert preview["phase"] == "pending-confirmation"
        assert preview["tailnetId"] == space_id
        assert preview["tailnetUnchanged"] is True
        done = service.remove(org, "user:bob", confirmed=True, **confirmation(preview))
        assert done["phase"] == "complete"
        assert done["tailnetId"] == space_id
        assert done["tailnetUnchanged"] is True

    assert not any(op == "member-revoke" for op, _ in fs.membership_sidecar.calls)
