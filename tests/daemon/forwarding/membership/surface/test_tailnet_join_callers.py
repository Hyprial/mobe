# Decision record (tailnet-module-unification slice 2, 2026-12-12):
# - Fail-first regression tests for migrating org join and resume caller paths
#   in org/network/tailnet and forwarding/membership/impl/network to
#   TailnetPort.join, removing duplicate redeem_once from migration.py and
#   attach(), and preserving sub-org targeting, peer mapping, wait budgets,
#   and durable progress callback ordering.
"""Focused tests for org join/resume caller migration to TailnetPort.join."""

from __future__ import annotations

from dataclasses import replace
import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget
from mobe.core.edge.services.forwarding.membership import (
    AttachReceipt,
    attach,
)
from mobe.core.edge.services.tailnet import TailnetService, receipt_path
from mobe.core.runtime.ports import (
    Binding,
    JoinReceipt,
    Op,
    ResumeReceipt,
    UserCell,
)
from mobe.identity import DeviceRecord, decode_invite, write_device_record
from tests.daemon.org.network.test_org_network_service import (
    FakeFs,
    NODE_ID,
    OWN_ADDRESS,
    OWNER,
    Recorder,
    _create_org_spaces,
    _invite_link,
    _service,
)
from tests.support.tailnet_membership import FakeMembershipSidecar, key, make_tailnet_service


def _seed_home(home: Path) -> Path:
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


def test_redeem_once_removed_and_attach_drops_duplicate_redeem_parameters() -> None:
    params = inspect.signature(attach).parameters
    assert "home" not in params
    assert "rpc" not in params
    assert "redeem" not in params
    assert "tailnet" in params
    assert "entry" in params
    assert "op" in params


def test_org_join_routes_redeem_and_resume_through_tailnet_port_with_callback_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_home(tmp_path)
    _freeze_invite_clock(monkeypatch)
    fs = FakeFs()
    _create_org_spaces(fs)
    service = _service(fs, tmp_path, recorder=Recorder())
    parsed = decode_invite(_invite_link())

    events: list[tuple[Any, ...]] = []
    real_join = service._tailnet.join

    def spy_join(target: Binding, entry: Any, op: Op) -> JoinReceipt:
        events.append(("port.join", target, type(entry).__name__, entry.announce, op.deadline))
        return real_join(target, entry, op)

    monkeypatch.setattr(service._tailnet, "join", spy_join)

    service._join_budget = JoinBudget(clock=lambda: 0.0)
    try:
        service._attach_tailnet(
            parsed,
            resuming=False,
            on_redeemed=lambda: events.append(("on_redeemed",)),
            before_announce=lambda: events.append(("before_announce",)) or 105.0,
        )
    finally:
        service._join_budget = None

    expected_target = Binding(
        kind="root",
        local_scope_id="space-group-acme",
        network_owner_id="space-group-acme",
        tailnet_id="space-group-acme",
        owns_network=True,
    )
    assert events == [
        ("port.join", expected_target, "RedeemInvite", False, 105.0),
        ("on_redeemed",),
        ("before_announce",),
    ]
    assert [op for op, _ in fs.membership_sidecar.calls] == [
        "membership-status",
        "invite-redeem",
        "member-announce",
    ]

    events.clear()
    fs.membership_sidecar.calls.clear()
    clock = [100.0]
    service._join_budget = JoinBudget(clock=lambda: clock[0])
    service._join_budget.deadline = 105.0
    try:
        resumed = service._attach_tailnet(
            parsed,
            resuming=True,
            on_redeemed=lambda: events.append(("on_redeemed",)),
            before_announce=lambda: events.append(("before_announce",))
            or service._join_budget.remaining("member-announce"),
        )
    finally:
        service._join_budget = None

    assert isinstance(resumed, JoinReceipt)
    assert resumed.redeemed is False
    assert resumed.already_redeemed is True
    assert resumed.announced is True
    assert events == [
        ("before_announce",),
        ("port.join", expected_target, "ResumeReceipt", True, 5.0),
    ]
    assert [op for op, _ in fs.membership_sidecar.calls] == [
        "membership-status",
        "member-announce",
    ]


def test_org_join_with_tailnet_port_only_does_not_require_legacy_membership_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_home(tmp_path)
    _freeze_invite_clock(monkeypatch)
    fs = FakeFs()
    _create_org_spaces(fs)
    tailnet = make_tailnet_service(
        tmp_path,
        rpc=fs.membership_sidecar.membership_request,
        own_address=lambda: OWN_ADDRESS,
    )
    recorder = Recorder()
    service = _service(
        fs,
        tmp_path,
        recorder=recorder,
        membership_request=None,
        tailnet=tailnet,
    )

    result = service.join(_invite_link())
    assert result["org"] == "group-acme"
    assert json.loads(receipt_path(tmp_path, "space-group-acme").read_text())["state"] == "complete"
    assert [op for op, _ in fs.membership_sidecar.calls][:3] == [
        "membership-status",
        "invite-redeem",
        "member-announce",
    ]


def test_sub_org_join_binds_sub_space_and_maps_inherited_root_peers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_home(tmp_path)
    _freeze_invite_clock(monkeypatch)
    fs = FakeFs()
    _create_org_spaces(fs, org="group-root")
    base = decode_invite(_invite_link())
    root_invite = dict(fs.membership_sidecar.tailnets["space-group-root"]["invites"])
    invite_payload = next(iter(root_invite.values()))["invite"]
    sub_parsed = replace(
        base,
        org="group-dept",
        space_id="space-group-dept",
        acl_space_id="space-group-dept-acl",
        parent_org="group-root",
        tailnet=invite_payload,
    )
    recorder = Recorder()
    service = _service(fs, tmp_path, recorder=recorder)

    seen_targets: list[Binding] = []
    real_join = service._tailnet.join

    def spy_join(target: Binding, entry: Any, op: Op) -> JoinReceipt:
        seen_targets.append(target)
        return real_join(target, entry, op)

    monkeypatch.setattr(service._tailnet, "join", spy_join)

    service._redeem_tailnet(sub_parsed)
    expected_sub = Binding(
        kind="sub",
        local_scope_id="space-group-dept",
        network_owner_id="space-group-root",
        tailnet_id="space-group-root",
        owns_network=False,
    )
    assert seen_targets == [expected_sub]
    assert receipt_path(tmp_path, "space-group-root").exists()
    assert not receipt_path(tmp_path, "space-group-dept").exists()

    peer_receipt = service._connect_join_peers(sub_parsed)
    assert peer_receipt == AttachReceipt(
        target=expected_sub,
        tailnet_changed=False,
        redeemed=False,
        announced=False,
        mapped_peers=("node-b",),
        redialed=True,
    )
    assert recorder.calls == [
        ("map-peer", "node-b", fs.membership_sidecar.tailnets["space-group-root"]["members"]["node-b"]["address"]),
        ("redial",),
    ]


def test_attach_tailnet_failure_and_budget_expiry_preserve_callback_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_home(tmp_path)
    _freeze_invite_clock(monkeypatch)
    fs = FakeFs()
    _create_org_spaces(fs)
    service = _service(fs, tmp_path, recorder=Recorder())
    parsed = decode_invite(_invite_link())

    events: list[str] = []
    fs.membership_sidecar.failures["invite-redeem"] = "AUTHORITY_UNREACHABLE"
    with pytest.raises(OrgNetworkError) as failed_redeem:
        service._attach_tailnet(
            parsed,
            resuming=False,
            on_redeemed=lambda: events.append("consumed"),
            before_announce=lambda: events.append("before_announce"),
        )
    assert failed_redeem.value.code == "AUTHORITY_UNREACHABLE"
    assert events == []

    del fs.membership_sidecar.failures["invite-redeem"]
    clock = [0.0]
    budget = JoinBudget(clock=lambda: clock[0])
    service._join_budget = budget

    def expire_on_consume() -> None:
        events.append("consumed")
        clock[0] = 106.0

    try:
        with pytest.raises(OrgNetworkError) as expired:
            service._attach_tailnet(
                parsed,
                resuming=False,
                on_redeemed=expire_on_consume,
                before_announce=lambda: budget.remaining("member-announce"),
            )
    finally:
        service._join_budget = None

    assert expired.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
    assert expired.value.details == {
        "operation": "join",
        "leg": "member-announce",
        "budgetSeconds": 105.0,
    }
    assert events == ["consumed"]
    assert not any(op == "member-announce" for op, _ in fs.membership_sidecar.calls)


def test_attach_personal_target_remains_noop(tmp_path: Path) -> None:
    sidecar = FakeMembershipSidecar()
    tailnet = TailnetService(home=tmp_path, rpc=sidecar.membership_request)
    personal = tailnet.bind(UserCell(uid="u.alice"))
    receipt = attach(
        personal,
        tailnet=tailnet,
        entry=ResumeReceipt(announce=True),
        op=Op(operation_id="personal-noop"),
        on_redeemed=lambda: pytest.fail("personal attach must not consume"),
        announce=lambda _tid: pytest.fail("personal attach must not announce"),
        peers=lambda _tid: pytest.fail("personal attach must not read peers"),
        map_peer=lambda _peer, _addr: pytest.fail("personal attach must not map"),
        redial=lambda: pytest.fail("personal attach must not redial"),
    )
    assert receipt == AttachReceipt(target=personal, tailnet_changed=False)
    assert sidecar.calls == []
