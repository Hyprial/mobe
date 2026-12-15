# Decision notes (OC6 V2 security regression suite):
# - Verifies fail-closed parent ownership and active tailnet authority checks on
#   sub-org create and repair (P1-1), non-reparentability of incomplete/unmarked
#   top-level directory spaces (P2-1), and depth >= 2 OrgFS ancestor checks
#   on sub-org join (P2-2).
"""OC6 V2 critic regression tests for sub-org authorization, top-level lock, and OrgFS chain validation."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
import json
from pathlib import Path
import uuid

import pytest

from mobe.core.app.composition.cells import cell_runtime
from mobe.core.domain.cells.kinds.org.cell_actor.sub_org import resolve_org_parent_param
from mobe.core.domain.cells.kinds.org.network import state as org_state
from mobe.core.domain.cells.kinds.org.network.create import OrgCreateResumeDenied, prepare_create
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.ipc import (
    ipc_org_create,
    ipc_org_invite,
    ipc_org_join,
    ipc_org_repair,
)
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.identity import ORG_META_DOC, decode_invite, encode_invite
from mobe.kernel import DaemonRequestError, keyed_cell_id
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    ALICE_OWNER,
    ALICE_UID,
    BOB_DEVICE_UID,
    BOB_OWNER,
    BOB_UID,
    _OrgApp,
)
from tests.daemon.org.cell_actor.test_sub_org import (
    _confirm_in_org,
    _network_orgs,
)
from tests.daemon.org.cell_actor.replica_support import link_replicas
from tests.support.tailnet_membership import FakeMembershipSidecar, member
from tests.support.org_keys import create_params, org_key

ALICE_DEVICE_UID_2 = "d" * 12 + "4" + "d" * 3 + "8" + "d" * 15
BOB_DEVICE_UID_2 = "e" * 12 + "4" + "e" * 3 + "8" + "e" * 15


def test_non_owner_member_cannot_create_or_repair_sub_org_or_forge_parent_binding(
    tmp_path: Path,
) -> None:
    """P1-1a: non-owner member cannot create/repair a sub-org or forge org.parent binding."""
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app_a = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    app_b = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        sidecar=sidecar.for_device(BOB_OWNER, "node-b"),
    )
    link_replicas(app_a, app_b)
    try:
        root = ipc_org_create(app_a, create_params(org_key("root")))
        root_space = root["spaceId"]

        root_inv = ipc_org_invite(app_a, {"org": org_key("root")})
        ipc_org_join(app_b, {"link": root_inv["link"]})
        _confirm_in_org(app_a, org_key("root"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)

        assert getattr(app_b, "_cell_runtime", None) is None
        with pytest.raises(DaemonRequestError) as create_err:
            ipc_org_create(app_b, create_params(org_key("bob-sub"), org_key("root")))
        assert create_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        bob_facade = app_b._require_orgfs_runtime().facade
        assert not any(sp.name == org_key("bob-sub") for sp in bob_facade.spaces())
        assert org_state.org_create_intent(app_b.mobe_home, org_key("bob-sub")) is None
        assert getattr(app_b, "_cell_runtime", None) is None

        app_b.network_isolated = True
        with pytest.raises(DaemonRequestError) as iso_err:
            ipc_org_create(app_b, create_params(org_key("bob-sub-iso"), org_key("root")))
        assert iso_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        runtime_b = cell_runtime(app_b)
        assert runtime_b is not None
        assert runtime_b.index().of_kind("org") == ()
        with pytest.raises(OrgNetworkError) as param_err:
            resolve_org_parent_param(
                app_b,
                runtime=runtime_b,
                org=org_key("bob-sub"),
                space_id=str(uuid.uuid4()),
                parent_org=org_key("root"),
            )
        assert param_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert runtime_b.index().of_kind("org") == ()

        app_b.network_isolated = False
        repair_space = org_key("bob-repair").removeprefix("group-")
        org_state.begin_org_create(
            app_b.mobe_home,
            org=org_key("bob-repair"),
            node_id="node-b",
            owner=f"user:{BOB_OWNER}",
            started_at="2026-11-23T00:00:00Z",
            parent=org_key("root"),
            parent_space_id=root_space,
            tailnet_id=root_space,
        )
        org_state.update_org_create(
            app_b.mobe_home, org_key("bob-repair"), directory_space_id=repair_space
        )
        bob_facade.create_space(org_key("bob-repair"), space_id=repair_space)

        preview = ipc_org_repair(app_b, {"org": org_key("bob-repair")})
        assert len(preview["candidates"]) == 1
        assert preview["candidates"][0]["repairable"] is False
        assert ipc_org_repair(app_b, {"org": org_key("bob-repair"), "apply": True})["repaired"] == []
        assert (
            runtime_b.lookup(keyed_cell_id("org", runtime_b.identity.authority, repair_space))
            is None
        )
    finally:
        app_b.close()
        app_a.close()


def test_non_authority_second_device_cannot_create_or_repair_sub_org(
    tmp_path: Path,
) -> None:
    """P1-1b: owner's non-authority second device fails closed with AUTHORITY_REQUIRED on create/repair."""
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app_a = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    app_a2 = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a2",
        device_uid=ALICE_DEVICE_UID_2,
        sidecar=sidecar.for_device(ALICE_OWNER, "node-a2"),
    )
    link_replicas(app_a, app_a2)
    try:
        root = ipc_org_create(app_a, create_params(org_key("root")))
        root_space = root["spaceId"]

        facade_a2 = app_a2._require_orgfs_runtime().facade
        facade_a2.mesh.join(root_space)
        facade_a2.mesh.join(root["aclSpaceId"])
        sidecar.tailnets[root_space]["members"]["node-a2"] = member(ALICE_OWNER, "node-a2")
        app_a2._forwarding_supervisor.leases[root_space] = 300

        status_a2 = app_a2._forwarding_supervisor.membership_request("membership-status", {})
        assert status_a2["tailnets"][0]["role"] == "member"
        assert status_a2["tailnets"][0]["authorityDeviceId"] == "node-a"

        with pytest.raises(DaemonRequestError) as create_err:
            ipc_org_create(app_a2, create_params(org_key("a2-sub"), org_key("root")))
        assert create_err.value.code == "AUTHORITY_REQUIRED"

        facade_a2 = app_a2._require_orgfs_runtime().facade
        assert not any(sp.name == org_key("a2-sub") for sp in facade_a2.spaces())
        assert org_state.org_create_intent(app_a2.mobe_home, org_key("a2-sub")) is None

        runtime_a2 = cell_runtime(app_a2)
        assert runtime_a2 is not None
        with pytest.raises(OrgNetworkError) as param_err:
            resolve_org_parent_param(
                app_a2,
                runtime=runtime_a2,
                org=org_key("a2-sub"),
                space_id=str(uuid.uuid4()),
                parent_org=org_key("root"),
            )
        assert param_err.value.code == "AUTHORITY_REQUIRED"

        repair_space = org_key("a2-repair").removeprefix("group-")
        org_state.begin_org_create(
            app_a2.mobe_home,
            org=org_key("a2-repair"),
            node_id="node-a2",
            owner=f"user:{ALICE_OWNER}",
            started_at="2026-11-23T00:00:00Z",
            parent=org_key("root"),
            parent_space_id=root_space,
            tailnet_id=root_space,
        )
        org_state.update_org_create(
            app_a2.mobe_home, org_key("a2-repair"), directory_space_id=repair_space
        )
        facade_a2.create_space(org_key("a2-repair"), space_id=repair_space)

        preview = ipc_org_repair(app_a2, {"org": org_key("a2-repair")})
        assert len(preview["candidates"]) == 1
        assert preview["candidates"][0]["repairable"] is False
        assert ipc_org_repair(app_a2, {"org": org_key("a2-repair"), "apply": True})["repaired"] == []
        assert (
            runtime_a2.lookup(keyed_cell_id("org", runtime_a2.identity.authority, repair_space))
            is None
        )

        ok = ipc_org_create(app_a, create_params(org_key("a1-sub"), org_key("root")))
        assert ok["parent"] == org_key("root")
        assert ok["tailnetId"] == root_space
    finally:
        app_a2.close()
        app_a.close()


def test_incomplete_or_unmarked_top_level_space_cannot_be_reparented(
    tmp_path: Path,
) -> None:
    """P2-1: incomplete/unmarked top-level directory spaces cannot be reparented via --parent."""
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    try:
        root = ipc_org_create(app, create_params(org_key("root")))
        root_space = root["spaceId"]
        facade = app._require_orgfs_runtime().facade
        store = OrgFsDirectoryStore(facade)
        runtime = cell_runtime(app)
        assert runtime is not None

        creating_space = facade.create_space(org_key("creating-top"), space_id=org_key("creating-top").removeprefix("group-"))
        store.put_org_meta(org_key("creating-top"), {"state": "creating"})
        with pytest.raises(DaemonRequestError) as creating_err:
            ipc_org_create(app, create_params(org_key("creating-top"), org_key("root")))
        assert creating_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        creating_meta = json.loads(facade.read_text(creating_space.space_id, ORG_META_DOC)[0])
        assert creating_meta == {"state": "creating"}
        assert org_state.org_create_intent(app.mobe_home, org_key("creating-top")) is None

        partial_space = facade.create_space(org_key("partial-top"), space_id=org_key("partial-top").removeprefix("group-"))
        store.put_org_meta(org_key("partial-top"), {"state": "partial"})
        with pytest.raises(DaemonRequestError) as partial_err:
            ipc_org_create(app, create_params(org_key("partial-top"), org_key("root")))
        assert partial_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        partial_meta = json.loads(facade.read_text(partial_space.space_id, ORG_META_DOC)[0])
        assert partial_meta == {"state": "partial"}
        assert org_state.org_create_intent(app.mobe_home, org_key("partial-top")) is None

        legacy_space = facade.create_space(org_key("legacy-top"), space_id=org_key("legacy-top").removeprefix("group-")).space_id
        sidecar.seed(legacy_space)
        with pytest.raises(DaemonRequestError) as legacy_err:
            ipc_org_create(app, create_params(org_key("legacy-top"), org_key("root")))
        assert legacy_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert org_state.org_create_intent(app.mobe_home, org_key("legacy-top")) is None

        self_tn_space = facade.create_space(org_key("self-tailnet"), space_id=org_key("self-tailnet").removeprefix("group-")).space_id
        sidecar.seed(self_tn_space)
        store.put_org_meta(
            org_key("self-tailnet"),
            {
                "state": "creating",
                "parent": org_key("root"),
                "parentSpaceId": root_space,
                "tailnetId": root_space,
            },
        )
        with pytest.raises(DaemonRequestError) as self_tn_err:
            ipc_org_create(app, create_params(org_key("self-tailnet"), org_key("root")))
        assert self_tn_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        repair_preview = ipc_org_repair(app, {"org": org_key("self-tailnet")})
        assert repair_preview["candidates"][0]["repairable"] is False
        with pytest.raises(OrgNetworkError) as self_param_err:
            resolve_org_parent_param(
                app,
                runtime=runtime,
                org=org_key("self-tailnet"),
                space_id=self_tn_space,
                parent_org=org_key("root"),
            )
        assert self_param_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        with pytest.raises(OrgCreateResumeDenied):
            prepare_create(
                fs=facade,
                home=app.mobe_home,
                node_id="node-a",
                owner=ALICE_OWNER,
                org=org_key("creating-top"),
                existing=creating_space,
                acl_space=None,
                binding_reason="missing-acl-binding",
                now=lambda: datetime.now(UTC),
                log=lambda *_args, **_kwargs: None,
                parent=org_key("root"),
                parent_space_id=root_space,
                tailnet_id=root_space,
            )

        facade.create_space(org_key("sub-meta-only"), space_id=org_key("sub-meta-only").removeprefix("group-"))
        store.put_org_meta(
            org_key("sub-meta-only"),
            {
                "state": "creating",
                "parent": org_key("root"),
                "parentSpaceId": root_space,
                "tailnetId": root_space,
            },
        )
        resumed = ipc_org_create(app, create_params(org_key("sub-meta-only"), org_key("root")))
        assert resumed["parent"] == org_key("root")
        assert resumed["tailnetId"] == root_space
    finally:
        app.close()


def test_depth_two_sub_org_join_checks_all_orgfs_ancestors_before_redeeming(
    tmp_path: Path,
) -> None:
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app_a = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    app_b = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        sidecar=sidecar.for_device(BOB_OWNER, "node-b"),
    )
    link_replicas(app_a, app_b)
    try:
        ipc_org_create(app_a, create_params(org_key("root")))
        ipc_org_create(app_a, create_params(org_key("dept"), org_key("root")))
        ipc_org_create(app_a, create_params(org_key("team"), org_key("dept")))

        root_inv = ipc_org_invite(app_a, {"org": org_key("root")})
        ipc_org_join(app_b, {"link": root_inv["link"]})
        _confirm_in_org(app_a, org_key("root"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)

        dept_inv = ipc_org_invite(app_a, {"org": org_key("dept")})
        ipc_org_join(app_b, {"link": dept_inv["link"]})
        _confirm_in_org(app_a, org_key("dept"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)

        team_inv = ipc_org_invite(app_a, {"org": org_key("team")})

        def redeem_count():
            return sum(op == "invite-redeem" for op, _ in app_b._forwarding_supervisor.calls)

        before = redeem_count()
        org_state.add_left_org(app_b.mobe_home, org_key("root"))
        with pytest.raises(DaemonRequestError) as left:
            ipc_org_join(app_b, {"link": team_inv["link"]})
        assert left.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert redeem_count() == before
        assert org_key("team") not in _network_orgs(app_b)
        org_state.clear_left_org(app_b.mobe_home, org_key("root"))

        ticket = decode_invite(team_inv["link"])
        assert ticket.tailnet is not None
        mismatched = encode_invite(replace(ticket, tailnet=ticket.tailnet | {"tailnetId": "unrelated"}))
        with pytest.raises(DaemonRequestError) as mismatch:
            ipc_org_join(app_b, {"link": mismatched})
        assert mismatch.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert redeem_count() == before
        assert org_key("team") not in _network_orgs(app_b)

        joined = ipc_org_join(app_b, {"link": team_inv["link"]})
        assert joined["org"] == org_key("team")
        assert redeem_count() == before + 1
    finally:
        app_b.close()
        app_a.close()


def test_sub_org_v3_parent_member_joins_with_original_device(tmp_path: Path) -> None:
    """Sub-org v3 case 1: an existing parent member joins a sub-org using their original device."""
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app_a = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    app_b = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        sidecar=sidecar.for_device(BOB_OWNER, "node-b"),
    )
    link_replicas(app_a, app_b)
    try:
        root = ipc_org_create(app_a, create_params(org_key("root")))
        root_space = root["spaceId"]
        dept = ipc_org_create(app_a, create_params(org_key("dept"), org_key("root")))

        root_inv = ipc_org_invite(app_a, {"org": org_key("root")})
        ipc_org_join(app_b, {"link": root_inv["link"]})
        _confirm_in_org(app_a, org_key("root"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)
        before_member = dict(sidecar.tailnets[root_space]["members"]["node-b"])

        dept_inv = ipc_org_invite(app_a, {"org": org_key("dept")})
        assert dept_inv["link"].startswith("mobe://join#v3.")
        assert "user" not in dept_inv
        assert "member" not in dept_inv
        assert "aclMember" not in dept_inv

        joined = ipc_org_join(app_b, {"link": dept_inv["link"]})
        assert joined["org"] == org_key("dept")
        assert joined["spaceId"] == dept["spaceId"]
        owner_fs = app_a._require_orgfs_runtime().facade
        assert f"user:{BOB_OWNER}" in {row.user for row in owner_fs.members(dept["spaceId"])}
        assert f"user:{BOB_OWNER}" in {row.user for row in owner_fs.members(dept["aclSpaceId"])}
        after_member = sidecar.tailnets[root_space]["members"]["node-b"]
        assert after_member["masterPublic"] == before_member["masterPublic"]
        assert after_member["serverPublic"] == before_member["serverPublic"]
        assert after_member["state"] == "active"
    finally:
        app_b.close()
        app_a.close()


def test_sub_org_v3_join_rejects_existing_sub_org_uid(tmp_path: Path) -> None:
    """Sub-org v3 case 2: redeeming a sub-org invite when the uid already belongs to the sub-org is refused."""
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app_a = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    app_b = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        sidecar=sidecar.for_device(BOB_OWNER, "node-b"),
    )
    link_replicas(app_a, app_b)
    try:
        ipc_org_create(app_a, create_params(org_key("root")))
        ipc_org_create(app_a, create_params(org_key("dept"), org_key("root")))

        root_inv = ipc_org_invite(app_a, {"org": org_key("root")})
        ipc_org_join(app_b, {"link": root_inv["link"]})
        _confirm_in_org(app_a, org_key("root"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)

        dept_inv = ipc_org_invite(app_a, {"org": org_key("dept")})
        ipc_org_join(app_b, {"link": dept_inv["link"]})
        _confirm_in_org(app_a, org_key("dept"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)

        duplicate_inv = ipc_org_invite(app_a, {"org": org_key("dept")})
        with pytest.raises(DaemonRequestError) as conflict:
            ipc_org_join(app_b, {"link": duplicate_inv["link"]})
        assert conflict.value.code == "MEMBER_CONFLICT"
    finally:
        app_b.close()
        app_a.close()


def test_sub_org_v3_join_rejects_root_member_with_different_key(tmp_path: Path) -> None:
    """Sub-org v3 case 3: a root member presenting a different device key is refused on sub-org join."""
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app_a = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    app_b = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        sidecar=sidecar.for_device(BOB_OWNER, "node-b"),
    )
    app_b_alt = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b-alt",
        device_uid=BOB_DEVICE_UID_2,
        sidecar=sidecar.for_device(BOB_OWNER, "node-b-alt"),
    )
    try:
        root = ipc_org_create(app_a, create_params(org_key("root")))
        root_space = root["spaceId"]
        dept = ipc_org_create(app_a, create_params(org_key("dept"), org_key("root")))

        link_replicas(app_a, app_b)
        root_inv = ipc_org_invite(app_a, {"org": org_key("root")})
        ipc_org_join(app_b, {"link": root_inv["link"]})
        _confirm_in_org(app_a, org_key("root"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)

        link_replicas(app_a, app_b_alt)
        alt_fs = app_b_alt._require_orgfs_runtime().facade
        alt_fs.mesh.join(root_space)
        alt_fs.mesh.join(root["aclSpaceId"])

        dept_inv = ipc_org_invite(app_a, {"org": org_key("dept")})
        with pytest.raises(DaemonRequestError) as conflict:
            ipc_org_join(app_b_alt, {"link": dept_inv["link"]})
        assert conflict.value.code == "MEMBER_CONFLICT"
        owner_fs = app_a._require_orgfs_runtime().facade
        assert f"user:{BOB_OWNER}" not in {row.user for row in owner_fs.members(dept["spaceId"])}
        assert f"user:{BOB_OWNER}" not in {row.user for row in owner_fs.members(dept["aclSpaceId"])}
        assert "node-b-alt" not in sidecar.tailnets[root_space]["members"]
    finally:
        app_b_alt.close()
        app_b.close()
        app_a.close()
