"""Focused tests for the internal network membership surface (slice 2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.services.forwarding.membership import (
    AttachReceipt,
    DetachReceipt,
    RemovalJournal,
    RevokeReceipt,
    attach,
    detach,
    revoke,
)
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.edge.services.tailnet import TailnetService, bind
from mobe.core.runtime.ports import (
    Binding,
    JoinReceipt,
    Op,
    RedeemInvite,
    ResumeReceipt,
    RootSpace,
    SubSpace,
    UserCell,
)
from mobe.kernel import subject_cell_id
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


def test_bind_root_sub_and_personal_targets() -> None:
    root = bind(RootSpace(space_id="space-root"))
    assert root == Binding(
        kind="root",
        local_scope_id="space-root",
        network_owner_id="space-root",
        tailnet_id="space-root",
        owns_network=True,
    )
    assert root.to_dict() == {
        "kind": "root",
        "localScopeId": "space-root",
        "networkOwnerId": "space-root",
        "tailnetId": "space-root",
        "ownsNetwork": True,
    }

    sub = bind(
        SubSpace(
            space_id="space-dept",
            root_space_id="space-root",
            parent_space_id="space-root",
        )
    )
    assert sub == Binding(
        kind="sub",
        local_scope_id="space-dept",
        network_owner_id="space-root",
        tailnet_id="space-root",
        owns_network=False,
    )

    grandchild = bind(
        SubSpace(
            space_id="space-team",
            root_space_id="space-root",
            parent_space_id="space-dept",
        )
    )
    assert grandchild == Binding(
        kind="sub",
        local_scope_id="space-team",
        network_owner_id="space-root",
        tailnet_id="space-root",
        owns_network=False,
    )

    expected_cell = subject_cell_id("user", "u.alice")
    personal = bind(UserCell(uid="u.alice"))
    assert personal == Binding(
        kind="personal",
        local_scope_id=expected_cell,
        network_owner_id=expected_cell,
        tailnet_id=expected_cell,
        owns_network=True,
    )
    personal_named = bind(UserCell(uid="user:u.alice", cell_id=expected_cell))
    assert personal_named == personal


@pytest.mark.parametrize(
    "scope",
    [
        RootSpace(space_id=""),
        SubSpace(space_id="space-child", root_space_id=""),
        SubSpace(space_id="", root_space_id="space-root"),
        SubSpace(space_id="space-child", root_space_id="space-child"),
        SubSpace(space_id="space-child", root_space_id="space-root", parent_space_id="space-child"),
        UserCell(uid=""),
        UserCell(uid="u."),
        UserCell(uid="u.alice", cell_id="c.mismatch"),
    ],
)
def test_bind_rejects_invalid_descriptors(scope: Any) -> None:
    with pytest.raises(ValueError):
        bind(scope)


def test_attach_root_preserves_order_of_redeem_consume_announce_map_and_redial(
    tmp_path: Path,
) -> None:
    events: list[tuple[Any, ...]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        events.append(("rpc", op, params.get("tailnetId") or params.get("invite", {}).get("tailnetId")))
        if op == "membership-status":
            return {"tailnets": []}
        assert op == "invite-redeem"
        return {"tailnetId": "space-root", "revision": 1}

    tailnet = TailnetService(home=tmp_path, rpc=rpc)
    target = bind(RootSpace(space_id="space-root"))
    receipt = attach(
        target,
        tailnet=tailnet,
        entry=RedeemInvite(invite=_sample_invite("space-root"), announce=False),
        op=Op(operation_id="attach-root-1"),
        on_redeemed=lambda: events.append(("consumed",)),
        announce=lambda tailnet_id: events.append(("announce", tailnet_id)),
        peers=lambda tailnet_id: {"peer-b": "addr-b", "peer-a": "addr-a"},
        map_peer=lambda peer, addr: events.append(("map", peer, addr)),
        redial=lambda: events.append(("redial",)),
    )

    assert receipt == AttachReceipt(
        target=target,
        tailnet_changed=True,
        redeemed=True,
        announced=True,
        mapped_peers=("peer-a", "peer-b"),
        redialed=True,
    )
    assert events == [
        ("rpc", "membership-status", None),
        ("rpc", "invite-redeem", "space-root"),
        ("consumed",),
        ("announce", "space-root"),
        ("map", "peer-a", "addr-a"),
        ("map", "peer-b", "addr-b"),
        ("redial",),
    ]


def test_attach_resuming_skips_redeem_and_consume(tmp_path: Path) -> None:
    events: list[tuple[Any, ...]] = []
    initialized = False

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        nonlocal initialized
        events.append(("rpc", op))
        if op == "membership-status":
            return {"tailnets": [{"tailnetId": "space-root"}] if initialized else []}
        if op == "invite-redeem":
            initialized = True
            return {"tailnetId": "space-root", "revision": 1}
        assert op == "member-announce"
        return {"tailnetId": "space-root", "revision": 2}

    tailnet = TailnetService(
        home=tmp_path,
        rpc=rpc,
        own_address=lambda: "100.64.0.2:41641",
    )
    target = bind(RootSpace(space_id="space-root"))
    tailnet.join(
        target,
        RedeemInvite(invite=_sample_invite("space-root"), announce=False),
        Op(operation_id="seed-redeem"),
    )
    events.clear()

    receipt = attach(
        target,
        tailnet=tailnet,
        entry=ResumeReceipt(
            invite_id="inv-1",
            expected_stage="complete",
            announce=True,
        ),
        op=Op(operation_id="resume-1"),
        on_redeemed=lambda: events.append(("consumed",)),
        redial=lambda: events.append(("redial",)),
    )
    assert receipt == AttachReceipt(
        target=target,
        tailnet_changed=True,
        redeemed=False,
        announced=True,
        mapped_peers=(),
        redialed=True,
    )
    assert events == [
        ("rpc", "membership-status"),
        ("rpc", "member-announce"),
        ("redial",),
    ]


def test_attach_receipt_flags_reflect_peer_connect_only_and_idle_work() -> None:
    mapped: list[tuple[str, str]] = []
    redials: list[str] = []
    target = bind(RootSpace(space_id="space-root"))

    peer_only = attach(
        target,
        peers=lambda _tid: {"peer-b": "addr-b", "peer-a": "addr-a"},
        map_peer=lambda peer, addr: mapped.append((peer, addr)),
        redial=lambda: redials.append("redial"),
    )
    assert peer_only == AttachReceipt(
        target=target,
        tailnet_changed=False,
        redeemed=False,
        announced=False,
        mapped_peers=("peer-a", "peer-b"),
        redialed=True,
    )
    assert mapped == [("peer-a", "addr-a"), ("peer-b", "addr-b")]
    assert redials == ["redial"]

    idle = attach(target)
    assert idle == AttachReceipt(
        target=target,
        tailnet_changed=False,
        redeemed=False,
        announced=False,
        mapped_peers=(),
        redialed=False,
    )


def test_attach_failure_stops_before_consume_and_redial(tmp_path: Path) -> None:
    events: list[str] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        events.append(op)
        if op == "membership-status":
            return {"tailnets": []}
        raise ForwardingSidecarError("timed out", code="MEMBERSHIP_SIDECAR_TIMEOUT")

    tailnet = TailnetService(home=tmp_path, rpc=rpc)
    target = bind(RootSpace(space_id="space-root"))
    with pytest.raises(ForwardingSidecarError) as caught:
        attach(
            target,
            tailnet=tailnet,
            entry=RedeemInvite(invite=_sample_invite("space-root"), announce=False),
            op=Op(operation_id="attach-fail-1"),
            on_redeemed=lambda: events.append("consumed"),
            announce=lambda _tid: events.append("announce"),
            redial=lambda: events.append("redial"),
        )
    assert caught.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
    assert events == ["membership-status", "invite-redeem"]


def test_attach_rejects_mismatched_invite_tailnet(tmp_path: Path) -> None:
    tailnet = TailnetService(
        home=tmp_path,
        rpc=lambda _op, _params: pytest.fail("rpc must not run on tailnet mismatch"),
    )
    target = bind(RootSpace(space_id="space-root"))
    with pytest.raises(ForwardingSidecarError) as caught:
        attach(
            target,
            tailnet=tailnet,
            entry=RedeemInvite(invite=_sample_invite("space-other"), announce=False),
            op=Op(operation_id="attach-mismatch"),
        )
    assert caught.value.code == "BAD_REQUEST"


def test_attach_bootstraps_sub_space_and_is_noop_for_personal_target(
    tmp_path: Path,
) -> None:
    events: list[tuple[Any, ...]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        events.append(("rpc", op))
        if op == "membership-status":
            return {"tailnets": []}
        assert op == "invite-redeem"
        return {"tailnetId": "space-root", "revision": 1}

    tailnet = TailnetService(home=tmp_path, rpc=rpc)
    sub_target = bind(
        SubSpace(
            space_id="space-dept",
            root_space_id="space-root",
            parent_space_id="space-root",
        )
    )
    sub_receipt = attach(
        sub_target,
        tailnet=tailnet,
        entry=RedeemInvite(invite=_sample_invite("space-root"), announce=False),
        op=Op(operation_id="attach-sub-1"),
        on_redeemed=lambda: events.append(("consumed",)),
        peers=lambda tid: {"peer-a": f"addr-{tid}"},
        map_peer=lambda peer, addr: events.append(("map", peer, addr)),
        redial=lambda: events.append(("redial",)),
    )
    assert sub_receipt == AttachReceipt(
        target=sub_target,
        tailnet_changed=True,
        redeemed=True,
        announced=False,
        mapped_peers=("peer-a",),
        redialed=True,
    )
    assert events == [
        ("rpc", "membership-status"),
        ("rpc", "invite-redeem"),
        ("consumed",),
        ("map", "peer-a", "addr-space-root"),
        ("redial",),
    ]

    personal = bind(UserCell(uid="u.alice"))
    personal_receipt = attach(
        personal,
        tailnet=TailnetService(
            home=tmp_path,
            rpc=lambda _op, _params: pytest.fail("personal target must not call rpc"),
        ),
        entry=RedeemInvite(invite=_sample_invite("space-root"), announce=False),
        op=Op(operation_id="attach-personal"),
        on_redeemed=lambda: pytest.fail("no-op target must not call on_redeemed"),
        announce=lambda _tid: pytest.fail("no-op target must not call announce"),
        peers=lambda _tid: pytest.fail("no-op target must not read peers"),
        map_peer=lambda _peer, _addr: pytest.fail("no-op target must not map peers"),
        redial=lambda: pytest.fail("no-op target must not redial"),
    )
    assert personal_receipt == AttachReceipt(target=personal, tailnet_changed=False)


def test_detach_root_runs_zenoh_before_tailnet_forget_and_local_cleanup() -> None:
    events: list[tuple[Any, ...]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        events.append(("rpc", op, dict(params)))
        return {"tailnetId": params["tailnetId"], "forgotten": True}

    target = bind(RootSpace(space_id="space-root"))
    receipt = detach(
        target,
        operation_id="op-leave-1",
        rpc=rpc,
        rebuild_zenoh=lambda tailnet_id: events.append(("zenoh", tailnet_id)),
        other_tailnet_ids=("space-other", None),
        clear_local_state=lambda tailnet_id: events.append(("clear", tailnet_id)),
    )

    assert receipt == DetachReceipt(
        target=target,
        tailnet_unchanged=False,
        zenoh_rebuilt=True,
        tailnet_forgotten=True,
        operation_id="op-leave-1",
        result={"tailnetId": "space-root", "forgotten": True},
    )
    assert events == [
        ("zenoh", "space-root"),
        (
            "rpc",
            "tailnet-forget",
            {"operationId": "op-leave-1", "tailnetId": "space-root", "left": True},
        ),
        ("clear", "space-root"),
    ]


def test_detach_requires_zenoh_rebuild_callback_for_last_owned_root() -> None:
    target = bind(RootSpace(space_id="space-root"))
    with pytest.raises(ValueError, match="rebuild_zenoh"):
        detach(
            target,
            operation_id="op-missing-rebuild",
            rpc=lambda _op, _params: pytest.fail("rpc must not run without rebuild_zenoh"),
        )


def test_detach_treats_missing_tailnet_as_completed_and_propagates_authority_refusal() -> None:
    cleared: list[str] = []
    rebuilt: list[str] = []
    target = bind(RootSpace(space_id="space-root"))

    def missing_rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        raise ForwardingSidecarError("absent", code="MEMBERSHIP_NOT_INITIALIZED")

    receipt = detach(
        target,
        operation_id="op-absent",
        rpc=missing_rpc,
        rebuild_zenoh=rebuilt.append,
        clear_local_state=cleared.append,
    )
    assert receipt == DetachReceipt(
        target=target,
        tailnet_unchanged=False,
        zenoh_rebuilt=True,
        tailnet_forgotten=True,
        operation_id="op-absent",
        result={"tailnetId": "space-root", "forgotten": True, "absent": True},
    )
    assert rebuilt == ["space-root"]
    assert cleared == ["space-root"]

    cleared.clear()
    rebuilt.clear()

    def refused_rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        raise ForwardingSidecarError("authority refused", code="LAST_AUTHORITY_REFUSED")

    with pytest.raises(ForwardingSidecarError) as caught:
        detach(
            target,
            operation_id="op-auth",
            rpc=refused_rpc,
            rebuild_zenoh=rebuilt.append,
            clear_local_state=cleared.append,
        )
    assert caught.value.code == "LAST_AUTHORITY_REFUSED"
    assert rebuilt == ["space-root"]
    assert cleared == []


@pytest.mark.parametrize(
    ("target", "other_tailnets"),
    [
        (bind(RootSpace(space_id="space-root")), ("space-root",)),
        (
            bind(SubSpace(space_id="space-dept", root_space_id="space-root", parent_space_id="space-root")),
            (),
        ),
        (bind(UserCell(uid="u.alice")), ()),
    ],
)
def test_detach_is_noop_when_shared_sub_or_personal(
    target: Binding, other_tailnets: tuple[str, ...]
) -> None:
    receipt = detach(
        target,
        operation_id="op-noop",
        rpc=None,
        rebuild_zenoh=None,
        other_tailnet_ids=other_tailnets,
        clear_local_state=lambda _tid: pytest.fail("no-op detach must not clear state"),
    )
    assert receipt == DetachReceipt(
        target=target,
        tailnet_unchanged=True,
        zenoh_rebuilt=False,
        tailnet_forgotten=False,
        operation_id="op-noop",
        result=None,
    )


def test_revoke_root_single_and_multi_device_and_empty_noop() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def rpc(op: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((op, dict(params)))
        return {"revision": 4, "propagation": "lease-bounded"}

    target = bind(RootSpace(space_id="space-root"))
    one = revoke(
        target,
        "dev-1",
        operation_id="op-rev-1",
        rpc=rpc,
        expected_revision=3,
    )
    assert one == RevokeReceipt(
        target=target,
        operation_id="op-rev-1",
        device_ids=("dev-1",),
        tailnet_unchanged=False,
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

    many = revoke(
        target,
        ["dev-1", "dev-2"],
        operation_id="op-rev-2",
        rpc=rpc,
        expected_revision=4,
        reason="self-leave",
    )
    assert many.device_ids == ("dev-1", "dev-2")
    assert calls[-1][1]["deviceIds"] == ["dev-1", "dev-2"]
    assert calls[-1][1]["reason"] == "self-leave"

    empty = revoke(target, (), operation_id="op-empty", rpc=rpc)
    assert empty == RevokeReceipt(
        target=target,
        operation_id="op-empty",
        device_ids=(),
        tailnet_unchanged=True,
        result=None,
    )
    assert len(calls) == 2


@pytest.mark.parametrize(
    "target",
    [
        bind(SubSpace(space_id="space-dept", root_space_id="space-root", parent_space_id="space-root")),
        bind(UserCell(uid="u.alice")),
    ],
)
def test_revoke_is_noop_for_sub_and_personal_targets(target: Binding) -> None:
    receipt = revoke(
        target,
        "dev-1",
        operation_id="op-sub",
        rpc=lambda _op, _params: pytest.fail("no-op revoke must not call rpc"),
    )
    assert receipt == RevokeReceipt(
        target=target,
        operation_id="op-sub",
        device_ids=(),
        tailnet_unchanged=True,
        result=None,
    )


def test_removal_journal_routes_member_revoke_through_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.edge.services.forwarding.membership import removal as removal_module

    routed: list[tuple[Binding, tuple[str, ...], str]] = []
    real_revoke = removal_module.revoke

    def spy_revoke(target: Binding, device_id: Any, **kwargs: Any) -> RevokeReceipt:
        receipt = real_revoke(target, device_id, **kwargs)
        routed.append((target, receipt.device_ids, kwargs["operation_id"]))
        return receipt

    monkeypatch.setattr(removal_module, "revoke", spy_revoke)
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

    journal = RemovalJournal(tmp_path, rpc, local_device="local")
    preview = journal.remove(
        "space-root", "bob", confirmed=False, upper=lambda: calls.append("orgfs")
    )
    result = journal.remove(
        "space-root",
        "bob",
        confirmed=True,
        upper=lambda: calls.append("orgfs"),
        **confirmation(preview),
    )

    assert result["phase"] == "complete"
    assert calls == ["membership-status", "membership-status", "orgfs", "member-revoke"]
    assert routed == [
        (
            bind(RootSpace(space_id="space-root")),
            ("b1",),
            preview["operationId"],
        )
    ]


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

    attach_calls: list[tuple[Binding, bool, bool, bool]] = []
    real_attach = tailnet_module.attach

    def spy_attach(target: Binding, **kwargs: Any) -> AttachReceipt:
        receipt = real_attach(target, **kwargs)
        attach_calls.append((target, receipt.tailnet_changed, receipt.redeemed, receipt.redialed))
        return receipt

    monkeypatch.setattr(tailnet_module, "attach", spy_attach)

    result = service.join(_invite_link())
    assert [step["kind"] for step in result["steps"]] == [
        "connect-inviter",
        "join-org",
        "register-device",
        "connect-members",
    ]
    expected_target = bind(RootSpace(space_id="space-group-acme"))
    assert join_calls == [(expected_target, True, False)]
    assert attach_calls == [
        (expected_target, False, False, True),
        (expected_target, False, False, True),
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
    from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddress, encode_address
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
    _create_org_spaces(fs)
    service = _service(fs, tmp_path, recorder=Recorder())
    _freeze_invite_clock(monkeypatch)
    base_parsed = decode_invite(_invite_link())
    monkeypatch.undo()
    future_ms = int((time.time() + 3600) * 1000)
    future_iso = datetime.fromtimestamp(future_ms / 1000, UTC).isoformat().replace("+00:00", "Z")
    future_tailnet = dict(base_parsed.tailnet, expiresAtMs=future_ms)
    fs.membership_sidecar.tailnets[base_parsed.space_id]["invites"][future_tailnet["inviteId"]] = {
        "invite": future_tailnet, "generation": "fixture-issue",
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
    address_text = encode_address(
        OrgAddress(
            issuer="https://auth.example",
            mailbox_id="mbx-1",
            org=parsed.org,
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
    assert join_targets == [bind(RootSpace(space_id=parsed.space_id))]
    assert attach_targets == [
        bind(RootSpace(space_id=parsed.space_id)),
        bind(RootSpace(space_id=parsed.space_id)),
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
        kind="sub",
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
