"""OC6: Sub-orgs (J18, J19, J24, O16) end-to-end cell, actor, tailnet, and convergence tests."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
import json
from pathlib import Path
from typing import Any
from types import SimpleNamespace
import uuid

import pytest
from jsonschema import Draft202012Validator

from mobe.core.app.composition.cells import cell_runtime
from mobe.core.domain.cells.kinds.org.cell_actor import (
    OrgMemberWrite,
    ensure_owner_org_cell,
    org_cell_actors,
    retire_owner_org_cell,
)
from mobe.core.domain.cells.kinds.org.cell_actor.sub_org import resolve_org_parent_param
from mobe.core.domain.cells.kinds.org.network import state as org_state
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.domain.cells.kinds.org.network.ipc import (
    ipc_org_create,
    ipc_org_invite,
    ipc_org_join,
    ipc_org_leave,
    ipc_org_list,
    ipc_org_remove,
    ipc_org_repair,
    process_leave_requests_for_app,
)
from mobe.core.domain.cells.kinds.org.membership.context import for_app
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.services.tailnet import receipt_path
from mobe.core.edge.api.request_catalog.org import ORG_LIST_SPEC
from mobe.identity import ORG_META_DOC
from mobe.core.domain.cells.kinds.org.org_directory import decode_invite
from mobe.kernel import DaemonRequestError, keyed_cell_id
from tests.daemon.cells.runtime.cell_runtime_support import uid_for
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    ALICE_OWNER,
    ALICE_UID,
    BOB_DEVICE_UID,
    BOB_OWNER,
    BOB_UID,
    _OrgApp,
)
from tests.daemon.org.cell_actor.replica_support import _confirm_in_org, link_replicas
from tests.support.tailnet_membership import FakeMembershipSidecar, confirm_ipc_removal
from tests.support.org_keys import create_params, org_key

CAROL_OWNER = "carol@example.com"
CAROL_UID = uid_for(f"user:{CAROL_OWNER}")
CAROL_DEVICE_UID = "c" * 12 + "4" + "c" * 3 + "8" + "c" * 15


def _network_orgs(app: _OrgApp) -> dict[str, dict[str, Any]]:
    """Return org entries keyed by org name from org.list."""
    return {item["org"]: item for item in ipc_org_list(app, {})["orgs"]}


def _all_spaces_have_member(fs, spaces, principal):
    return all(principal in {row.user for row in fs.members(space)} for space in spaces)


def test_sub_org_inherits_parent_tailnet_with_separate_orgfs_space_and_nesting(
    tmp_path: Path,
) -> None:
    """Sub-org and nested grandchild reuse parent tailnetId without calling membership-init."""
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

        dept = ipc_org_create(app, create_params(org_key("dept"), org_key("root")))
        dept_space = dept["spaceId"]

        team = ipc_org_create(app, create_params(org_key("team"), org_key("dept")))
        team_space = team["spaceId"]

        assert len({root_space, dept_space, team_space}) == 3
        assert root["aclSpaceId"] != dept["aclSpaceId"]
        assert dept["aclSpaceId"] != team["aclSpaceId"]
        assert dept["parent"] == org_key("root")
        assert dept["tailnetId"] == root_space
        assert team["parent"] == org_key("dept")
        assert team["tailnetId"] == root_space

        init_calls = [params for op, params in sidecar.calls if op == "membership-init"]
        assert [call["tailnetId"] for call in init_calls] == [root_space]

        runtime = cell_runtime(app)
        assert runtime is not None
        root_cell = runtime.lookup(keyed_cell_id("org", runtime.identity.authority, root_space))
        dept_cell = runtime.lookup(keyed_cell_id("org", runtime.identity.authority, dept_space))
        team_cell = runtime.lookup(keyed_cell_id("org", runtime.identity.authority, team_space))
        assert root_cell is not None and dept_cell is not None and team_cell is not None
        assert root_cell.param("org.parent") is None
        assert root_cell.param("org.tailnet") == root_space
        assert dept_cell.param("org.parent") == {
            "cellId": root_cell.cell_id,
            "directorySpace": root_space,
            "owner": f"u.{ALICE_UID}",
        }
        assert dept_cell.param("org.tailnet") == root_space
        assert team_cell.param("org.parent") == {
            "cellId": dept_cell.cell_id,
            "directorySpace": dept_space,
            "owner": f"u.{ALICE_UID}",
        }
        assert team_cell.param("org.tailnet") == root_space

        listed = {item["org"]: item for item in ipc_org_list(app, {})["orgs"]}
        assert listed[org_key("dept")]["parent"] == org_key("root")
        assert listed[org_key("dept")]["tailnetId"] == root_space
        assert listed[org_key("dept")]["authorityDevice"] == listed[org_key("root")]["authorityDevice"]
        assert listed[org_key("team")]["parent"] == org_key("dept")
        assert listed[org_key("team")]["tailnetId"] == root_space

        published = for_app(app).listing()
        errors = [e.message for e in Draft202012Validator(ORG_LIST_SPEC.result_schema).iter_errors(published)]
        assert errors == []
        rows = {item["org"]: item for item in published["orgs"]}
        assert rows[org_key("team")]["parent"] == org_key("dept")
        assert rows[org_key("team")]["tailnetId"] == root_space
    finally:
        app.close()


def test_sub_org_creation_rejects_missing_deleted_and_self_parent(tmp_path: Path) -> None:
    """Creating a sub-org fails closed on unknown, self, or deleted parent."""
    app = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
    )
    try:
        with pytest.raises(DaemonRequestError) as missing:
            ipc_org_create(app, create_params(org_key("child"), org_key("missing")))
        assert missing.value.code == "unknown-space"

        root_info = ipc_org_create(app, create_params(org_key("root")))
        with pytest.raises(DaemonRequestError) as self_err:
            ipc_org_create(app, create_params(org_key("root"), org_key("root")))
        assert self_err.value.code == "INVALID_ARGUMENT"

        OrgFsDirectoryStore(app._require_orgfs_runtime().facade).put_org_meta(
            org_key("root"), {"state": "deleted"}
        )
        retire_owner_org_cell(app, org=org_key("root"), space_id=root_info["spaceId"])
        with pytest.raises(DaemonRequestError) as deleted_err:
            ipc_org_create(app, create_params(org_key("child"), org_key("root")))
        assert deleted_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    finally:
        app.close()


def test_sub_org_membership_requires_parent_and_is_non_transitive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """J24: non-parent member refused on invite/join/upsert; sub-org membership does not propagate up or sideways."""
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app_a = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    bob_runtime = SimpleNamespace(facade=LocalOrgFs(author=f"user:{BOB_OWNER}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    app_b = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        runtime=bob_runtime,
        sidecar=sidecar.for_device(BOB_OWNER, "node-b"),
    )
    link_replicas(app_a, app_b)
    try:
        root = ipc_org_create(app_a, create_params(org_key("root")))
        root_space = root["spaceId"]

        dept_a = ipc_org_create(app_a, create_params(org_key("dept-a"), org_key("root")))
        dept_b = ipc_org_create(app_a, create_params(org_key("dept-b"), org_key("root")))

        with pytest.raises(OrgNetworkError) as upsert_denied:
            org_cell_actors(app_a).for_org(org_key("dept-a")).upsert_member(
                OrgMemberWrite(
                    uid_ref=f"u.{BOB_UID}",
                    username=BOB_OWNER,
                    role="member",
                    invited_by=f"u.{ALICE_UID}",
                    joined_at_ms=2_000,
                )
            )
        assert upsert_denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        root_invite = ipc_org_invite(app_a, {"org": org_key("root")})
        sub_invite_before_bob_joins_root = ipc_org_invite(app_a, {"org": org_key("dept-a")})
        parsed = decode_invite(sub_invite_before_bob_joins_root["link"])
        assert parsed.parent_org == org_key("root")
        assert parsed.tailnet is not None
        assert parsed.tailnet["version"] == 3
        assert parsed.tailnet["tailnetId"] == root_space
        assert "owner" not in parsed.tailnet

        with pytest.raises(DaemonRequestError) as join_denied:
            ipc_org_join(app_b, {"link": sub_invite_before_bob_joins_root["link"]})
        assert join_denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        app_b._await_forwarding_reconcile("org-join", timeout=1.0)
        fs = app_a._require_orgfs_runtime().facade
        child_spaces = (
            dept_a["spaceId"], fs.space_meta(dept_a["spaceId"])["aclSpaceId"],
            dept_b["spaceId"], fs.space_meta(dept_b["spaceId"])["aclSpaceId"],
        )
        assert all(
            f"user:{BOB_OWNER}" not in {row.user for row in fs.members(space_id)}
            for space_id in child_spaces
        )

        ipc_org_join(app_b, {"link": root_invite["link"]})
        app_b._await_forwarding_reconcile("org-join", timeout=1.0)
        root_acl = fs.space_meta(root_space)["aclSpaceId"]
        assert _all_spaces_have_member(fs, (root_space, root_acl), f"user:{BOB_OWNER}")
        _confirm_in_org(app_a, org_key("root"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)
        sub_invite_ok = ipc_org_invite(app_a, {"org": org_key("dept-a")})
        assert root_invite["link"] != sub_invite_ok["link"]
        joined = ipc_org_join(app_b, {"link": sub_invite_ok["link"]})
        assert joined["org"] == org_key("dept-a")
        app_b._await_forwarding_reconcile("org-join", timeout=1.0)
        child_acl = fs.space_meta(dept_a["spaceId"])["aclSpaceId"]
        assert _all_spaces_have_member(fs, (dept_a["spaceId"], child_acl), f"user:{BOB_OWNER}")

        org_cell_actors(app_a).for_org(org_key("dept-a")).upsert_member(OrgMemberWrite(
            uid_ref=f"u.{BOB_UID}", username=BOB_OWNER, role="admin",
            invited_by=f"u.{ALICE_UID}", joined_at_ms=3_000,
            devices=({"deviceUid": f"d.{BOB_DEVICE_UID}", "keyId": None,
                     "publicKey": None, "verifiedAtMs": 3_000},),
        ))

        root_actor = org_cell_actors(app_a).for_org(org_key("root"))
        root_cell = root_actor.remove_member(f"u.{BOB_UID}")
        assert not root_cell.has_member(f"u.{BOB_UID}")
        root_members = {m.username: m for m in root_actor.roster().members}
        assert set(root_members) == {ALICE_OWNER, BOB_OWNER}
        assert root_members[BOB_OWNER].role == "member"
        assert root_members[BOB_OWNER].uid_ref is None

        dept_actor = org_cell_actors(app_a).for_org(org_key("dept-a"))
        snapshot = dept_actor.snapshot()
        roster = dept_actor.roster()
        assert snapshot.parent_org == roster.parent_org == org_key("root")
        assert snapshot.tailnet_id == roster.tailnet_id == root_space
        assert not snapshot.parent_missing and not roster.parent_missing
        child_members = {m.username: m for m in roster.members}
        assert set(child_members) == {ALICE_OWNER, BOB_OWNER}
        assert child_members[BOB_OWNER].uid_ref is None
        assert child_members[BOB_OWNER].in_parent is True
        assert snapshot.out_of_parent_members == roster.out_of_parent_members == ()

        replica_roster = org_cell_actors(app_b).for_org(org_key("dept-a")).roster()
        replica_members = {m.username: m for m in replica_roster.members}
        assert replica_roster.source == "orgfs-readonly"
        assert replica_members[BOB_OWNER].uid_ref == f"u.{BOB_UID}"
        assert replica_members[BOB_OWNER].in_parent is True

        sibling_roster = org_cell_actors(app_a).for_org(org_key("dept-b")).roster()
        assert sibling_roster.tailnet_id == root_space
        assert {m.username for m in sibling_roster.members} == {ALICE_OWNER}

        with pytest.raises(OrgNetworkError) as sibling_upsert:
            org_cell_actors(app_a).for_org(org_key("dept-b")).upsert_member(
                OrgMemberWrite(
                    uid_ref=f"u.{CAROL_UID}",
                    username=CAROL_OWNER,
                    role="member",
                    invited_by=f"u.{ALICE_UID}",
                    joined_at_ms=4_000,
                )
            )
        assert sibling_upsert.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        app_c = _OrgApp(
            tmp_path,
            owner=CAROL_OWNER,
            user_id=CAROL_UID,
            node_id="node-c",
            device_uid=CAROL_DEVICE_UID,
            sidecar=sidecar.for_device(CAROL_OWNER, "node-c"),
        )
        try:
            sibling_inv = ipc_org_invite(app_a, {"org": org_key("dept-b")})
            with pytest.raises(DaemonRequestError) as sibling_join:
                ipc_org_join(app_c, {"link": sibling_inv["link"]})
            assert sibling_join.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        finally:
            app_c.close()
        assert dept_a["spaceId"] != dept_b["spaceId"]

        fs = app_a._require_orgfs_runtime().facade
        read_members = fs.members

        def unavailable_parent(space_id: str):
            if space_id == root_space:
                raise OrgFsError("unavailable")
            return read_members(space_id)

        monkeypatch.setattr(fs, "members", unavailable_parent)
        with pytest.raises(OrgNetworkError) as unreadable:
            dept_actor.roster()
        assert unreadable.value.code == "ORG_CELL_UNAVAILABLE"
        assert isinstance(unreadable.value.__cause__, OrgFsError)
        unavailable_snapshot = dept_actor.snapshot()
        assert unavailable_snapshot.parent_org == org_key("root")
        assert unavailable_snapshot.out_of_parent_members == ()
    finally:
        app_b.close()
        app_a.close()


def test_sub_org_refuses_device_selection_and_keeps_membership(tmp_path: Path) -> None:
    from mobe.core.domain.cells.kinds.org.network.create.sub_org import sub_org_removal
    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError

    removed = []
    request = dict(home=tmp_path, org="child", space_id="child-space", tailnet_id="root-space",
                   user="user:member", self_leave=False, upper=lambda: removed.append(True))
    with pytest.raises(OrgNetworkError, match="root org") as refused:
        sub_org_removal(**request, confirmed=False, operation_id=None, device_ids=["device-a"])
    assert refused.value.code == "INVALID_ARGUMENT"
    assert not list(tmp_path.rglob("*.json"))
    preview = sub_org_removal(**request, confirmed=False, operation_id=None, device_ids=None)
    with pytest.raises(OrgNetworkError) as stale_selection:
        sub_org_removal(**request, confirmed=True, operation_id=preview["operationId"], device_ids=["device-a"])
    assert stale_selection.value.code == "INVALID_ARGUMENT"
    assert removed == []
    done = sub_org_removal(**request, confirmed=True, operation_id=preview["operationId"], device_ids=[])
    assert done["tailnetUnchanged"] and removed == [True]


@pytest.mark.parametrize("self_leave", [False, True], ids=["removed", "left"])
def test_parent_removal_and_leave_converge_without_auto_pruning_or_revoking_on_sub_org_only(
    tmp_path: Path, self_leave: bool,
) -> None:
    """O16: removing from sub-org leaves shared tailnet intact; removing/leaving parent flags out_of_parent_members without pruning child roster and blocks new child actions."""
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    bob_runtime = OrgFsRuntime(tmp_path / "home-node-b" / "state", node_id="node-b", author=f"user:{BOB_OWNER}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    bob_sidecar = sidecar.for_device(BOB_OWNER, "node-b")
    app_b = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        runtime=bob_runtime,
        sidecar=bob_sidecar,
    )
    link_replicas(app, app_b)
    try:
        root = ipc_org_create(app, create_params(org_key("root")))
        root_space = root["spaceId"]
        root_inv = ipc_org_invite(app, {"org": org_key("root")})
        ipc_org_join(app_b, {"link": root_inv["link"]})
        app_b._await_forwarding_reconcile("org-join", timeout=1.0)
        _confirm_in_org(app, org_key("root"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)

        dept = ipc_org_create(app, create_params(org_key("dept"), org_key("root")))
        dept_space = dept["spaceId"]
        dept_inv = ipc_org_invite(app, {"org": org_key("dept")})
        ipc_org_join(app_b, {"link": dept_inv["link"]})
        app_b._await_forwarding_reconcile("org-join", timeout=1.0)
        _confirm_in_org(app, org_key("dept"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)
        owner_fs = app._require_orgfs_runtime().facade
        bob_principal = f"user:{BOB_OWNER}"
        assert bob_principal in {row.user for row in owner_fs.members(dept_space)}
        assert bob_principal in {row.user for row in bob_runtime.facade.members(dept_space)}

        sub_preview = ipc_org_remove(app, {"org": org_key("dept"), "user": f"user:{BOB_OWNER}"})
        assert sub_preview["requiresConfirmation"] is True
        sub_removed = ipc_org_remove(
            app,
            {
                "org": org_key("dept"),
                "user": f"user:{BOB_OWNER}",
                "confirmed": True,
                "operationId": sub_preview["operationId"],
                "deviceIds": list(sub_preview["deviceIds"]),
            },
        )
        assert sub_removed["phase"] == "complete"
        assert sub_removed["tailnetUnchanged"] is True
        app_b._await_forwarding_reconcile("org-join", timeout=1.0)
        department_invite_id = decode_invite(dept_inv["link"]).tailnet["inviteId"]
        withdrawn = sidecar.tailnets[root_space]["invites"][department_invite_id]
        receipt = withdrawn["decision"]
        assert (receipt["state"], receipt["generation"], withdrawn["withdrawn"]) == ("withdrawn", withdrawn["generation"], True)
        assert all(op != "member-revoke" for op, _ in sidecar.calls + bob_sidecar.calls)

        root_actor = org_cell_actors(app).for_org(org_key("root"))
        root_members = {m.username: m for m in root_actor.roster().members}
        assert root_members[BOB_OWNER].uid_ref is None
        assert root_members[BOB_OWNER].role == "member"

        dept_actor = org_cell_actors(app).for_org(org_key("dept"))
        for fs in (owner_fs, bob_runtime.facade):
            assert bob_principal not in {row.user for row in fs.members(dept_space)}
        assert {m.username for m in dept_actor.roster().members} == {ALICE_OWNER}
        re_invite = ipc_org_invite(app, {"org": org_key("dept")})
        re_invite_id = decode_invite(re_invite["link"]).tailnet["inviteId"]
        rejoined = ipc_org_join(app_b, {"link": re_invite["link"]})
        assert rejoined["spaceId"] == dept_space
        app_b._await_forwarding_reconcile("org-join", timeout=1.0)
        reissued = sidecar.tailnets[root_space]["invites"][re_invite_id]
        assert reissued["generation"] != withdrawn["generation"]
        assert reissued["decision"]["state"] == "redeemed"
        assert bob_principal in {row.user for row in owner_fs.members(dept_space)}
        assert bob_principal in {row.user for row in bob_runtime.facade.members(dept_space)}
        child_cell = dept_actor.remove_member(f"u.{BOB_UID}")
        assert not child_cell.has_member(f"u.{BOB_UID}")

        if self_leave:
            redemption = receipt_path(app_b.mobe_home, root_space)
            before_leave = redemption.read_bytes()
            left = confirm_ipc_removal(ipc_org_leave, app_b, {"org": org_key("root")})
            assert left["phase"] == "complete"
            assert redemption.read_bytes() == before_leave
            replica_dept = org_cell_actors(app_b).for_org(org_key("dept"))
            assert replica_dept.snapshot().parent_missing is True
            assert replica_dept.roster().parent_missing is True

        removed = confirm_ipc_removal(
            ipc_org_remove, app, {"org": org_key("root"), "user": bob_principal},
        )
        assert removed["phase"] == "complete"
        app_b._await_forwarding_reconcile("org-join", timeout=1.0)
        revoke_calls_after_parent = [
            params for op, params in sidecar.calls + bob_sidecar.calls if op == "member-revoke"
        ]
        assert [c["tailnetId"] for c in revoke_calls_after_parent] == [root_space]

        assert bob_principal not in {row.user for row in owner_fs.members(root_space)}
        for fs in (owner_fs, bob_runtime.facade):
            assert bob_principal in {row.user for row in fs.members(dept_space)}

        for viewer, expected_uid in ((app, None), (app_b, f"u.{BOB_UID}")):
            actor = org_cell_actors(viewer).for_org(org_key("dept"))
            snapshot = actor.snapshot()
            roster = actor.roster()
            assert snapshot.parent_org == roster.parent_org == org_key("root")
            assert snapshot.tailnet_id == roster.tailnet_id == root_space
            locally_left_parent = self_leave and viewer is app_b
            assert snapshot.parent_missing == roster.parent_missing == locally_left_parent
            members = {m.username: m for m in roster.members}
            assert set(members) == {ALICE_OWNER, BOB_OWNER}
            assert members[BOB_OWNER].uid_ref == expected_uid
            assert members[BOB_OWNER].in_parent is False
            assert members[ALICE_OWNER].in_parent is not locally_left_parent
            expected_out = (ALICE_OWNER, expected_uid) if locally_left_parent else (
                expected_uid or BOB_OWNER,
            )
            assert snapshot.out_of_parent_members == expected_out
            assert roster.out_of_parent_members == expected_out

        post_remove_inv = ipc_org_invite(app, {"org": org_key("dept")})
        with pytest.raises(DaemonRequestError) as post_remove_join:
            ipc_org_join(app_b, {"link": post_remove_inv["link"]})
        assert post_remove_join.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        with pytest.raises(OrgNetworkError) as post_remove_upsert:
            dept_actor.upsert_member(
                OrgMemberWrite(
                    uid_ref=f"u.{BOB_UID}",
                    username=BOB_OWNER,
                    role="member",
                    invited_by=f"u.{ALICE_UID}",
                    joined_at_ms=4_000,
                )
            )
        assert post_remove_upsert.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        OrgFsDirectoryStore(app._require_orgfs_runtime().facade).put_org_meta(
            org_key("root"), {"state": "deleted"}
        )
        retire_owner_org_cell(app, org=org_key("root"), space_id=root_space)
        after_delete_snap = dept_actor.snapshot()
        after_delete_roster = dept_actor.roster()
        assert after_delete_snap.parent_missing and after_delete_roster.parent_missing
        assert after_delete_snap.parent_org == after_delete_roster.parent_org == org_key("root")
        assert after_delete_snap.out_of_parent_members == after_delete_roster.out_of_parent_members
        assert set(after_delete_roster.out_of_parent_members) == {f"u.{ALICE_UID}", BOB_OWNER}
        assert {m.username for m in after_delete_roster.members} == {ALICE_OWNER, BOB_OWNER}

        with pytest.raises(DaemonRequestError) as nested_blocked:
            ipc_org_create(app, create_params(org_key("team"), org_key("dept")))
        assert nested_blocked.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        if self_leave:
            last_left = confirm_ipc_removal(ipc_org_leave, app_b, {"org": org_key("dept")})
            assert last_left["phase"] == "complete"
            assert not redemption.exists()
    finally:
        app_b.close()
        bob_runtime.close()
        app.close()


def test_sub_org_leave_and_repair_preserve_inherited_tailnet(tmp_path: Path) -> None:
    """Member leaving sub-org stays on parent tailnet; repairing interrupted sub-org skips membership-init."""
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app_a = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    bob_runtime = OrgFsRuntime(tmp_path / "home-node-b" / "state", node_id="node-b", author=f"user:{BOB_OWNER}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    app_b = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        runtime=bob_runtime,
        sidecar=sidecar.for_device(BOB_OWNER, "node-b"),
    )
    link_replicas(app_a, app_b)
    try:
        root = ipc_org_create(app_a, create_params(org_key("root")))
        root_space = root["spaceId"]
        root_inv = ipc_org_invite(app_a, {"org": org_key("root")})
        ipc_org_join(app_b, {"link": root_inv["link"]})
        _confirm_in_org(app_a, org_key("root"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)

        ipc_org_create(app_a, create_params(org_key("dept"), org_key("root")))
        dept_inv = ipc_org_invite(app_a, {"org": org_key("dept")})
        ipc_org_join(app_b, {"link": dept_inv["link"]})
        _confirm_in_org(app_a, org_key("dept"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)

        saved = receipt_path(app_b.mobe_home, root_space)
        root_credentials = saved.read_bytes()
        left = confirm_ipc_removal(ipc_org_leave, app_b, {"org": org_key("dept")})
        assert left["phase"] == "complete"
        assert left["tailnetUnchanged"] is True
        assert saved.read_bytes() == root_credentials
        swept = process_leave_requests_for_app(app_a)["processed"]
        assert [(item["org"], item["user"], item["removedDevices"]) for item in swept] == [
            (org_key("dept"), BOB_OWNER, []),
        ]
        assert org_key("root") in _network_orgs(app_b)
        assert org_key("dept") not in _network_orgs(app_b)

        broken = "group-broken-sub"
        broken_space = str(uuid.uuid4())
        org_state.begin_org_create(
            app_a.mobe_home,
            org=broken,
            node_id="node-a",
            owner=f"user:{ALICE_OWNER}",
            started_at="2026-11-23T00:00:00Z",
            parent=org_key("root"),
            parent_space_id=root_space,
            tailnet_id=root_space,
        )
        org_state.update_org_create(
            app_a.mobe_home,
            broken,
            directory_space_id=broken_space,
        )
        app_a._require_orgfs_runtime().facade.create_space(
            broken,
            space_id=broken_space,
        )

        before_init_count = len(
            [params for op, params in sidecar.calls if op == "membership-init"]
        )
        repaired = ipc_org_repair(app_a, {"apply": True})
        assert any(item["org"] == broken for item in repaired["repaired"])
        after_init_count = len(
            [params for op, params in sidecar.calls if op == "membership-init"]
        )
        assert after_init_count == before_init_count
        net = _network_orgs(app_a)[broken]
        assert net["parent"] == org_key("root")
        assert net["tailnetId"] == root_space
    finally:
        app_b.close()
        bob_runtime.close()
        app_a.close()


def test_member_readonly_lookup_does_not_initialize_cell_runtime_or_write_cell(
    tmp_path: Path,
) -> None:
    """P1-1: member read-only lookup never initializes cell runtime or writes owner cells."""
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app_a = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        sidecar=sidecar,
    )
    bob_runtime = SimpleNamespace(facade=LocalOrgFs(author=f"user:{BOB_OWNER}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    app_b = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        runtime=bob_runtime,
        sidecar=sidecar.for_device(BOB_OWNER, "node-b"),
    )
    link_replicas(app_a, app_b)
    try:
        root = ipc_org_create(app_a, create_params(org_key("root")))
        root_inv = ipc_org_invite(app_a, {"org": org_key("root")})
        ipc_org_join(app_b, {"link": root_inv["link"]})
        _confirm_in_org(app_a, org_key("root"), BOB_OWNER, BOB_UID, BOB_DEVICE_UID)

        ipc_org_create(app_a, create_params(org_key("dept"), org_key("root")))
        dept_inv = ipc_org_invite(app_a, {"org": org_key("dept")})

        assert getattr(app_b, "_cell_runtime", None) is None
        assert not (app_b.state_dir / "cells.sqlite3").exists()

        assert ipc_org_join(app_b, {"link": dept_inv["link"]})["org"] == org_key("dept")
        assert getattr(app_b, "_cell_runtime", None) is None
        assert not (app_b.state_dir / "cells.sqlite3").exists()

        runtime_b = cell_runtime(app_b)
        assert runtime_b is not None
        assert runtime_b.index().of_kind("org") == ()

        ipc_org_create(app_a, create_params(org_key("other-dept"), org_key("root")))
        fresh = ipc_org_invite(app_a, {"org": org_key("other-dept")})
        assert ipc_org_join(app_b, {"link": fresh["link"]})["org"] == org_key("other-dept")
        assert runtime_b.index().of_kind("org") == ()
        assert ensure_owner_org_cell(app_b, org=org_key("root"), space_id=root["spaceId"]) is None
        assert runtime_b.index().of_kind("org") == ()
    finally:
        app_b.close()
        app_a.close()


def test_active_top_level_org_cannot_be_reparented_or_fork_cell_metadata(
    tmp_path: Path,
) -> None:
    """P1-2: reparenting an active top-level org fails closed without splitting metadata and cell."""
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
        ipc_org_create(app, create_params(org_key("root")))
        plain = ipc_org_create(app, create_params(org_key("plain")))
        plain_space = plain["spaceId"]

        with pytest.raises(DaemonRequestError) as reparent_err:
            ipc_org_create(app, create_params(org_key("plain"), org_key("root")))
        assert reparent_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        raw_meta, _ver = app._require_orgfs_runtime().facade.read_text(plain_space, ORG_META_DOC)
        meta = json.loads(raw_meta)
        assert meta["state"] == "active"
        assert "parent" not in meta
        assert "parentSpaceId" not in meta
        assert "tailnetId" not in meta

        listed = _network_orgs(app)[org_key("plain")]
        assert "parent" not in listed
        assert "tailnetId" not in listed

        runtime = cell_runtime(app)
        assert runtime is not None
        plain_cell = runtime.lookup(keyed_cell_id("org", runtime.identity.authority, plain_space))
        assert plain_cell is not None
        assert plain_cell.param("org.parent") is None
        assert plain_cell.param("org.tailnet") == plain_space

        with pytest.raises(OrgNetworkError) as cell_err:
            ensure_owner_org_cell(
                app, org=org_key("plain"), space_id=plain_space, parent=org_key("root")
            )
        assert cell_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        idempotent = ipc_org_create(app, create_params(org_key("plain")))
        assert idempotent["spaceId"] == plain_space
        assert "parent" not in idempotent
    finally:
        app.close()


def test_repair_validates_parent_space_id_and_preserves_sub_org_fields(
    tmp_path: Path,
) -> None:
    """P1-3: org.repair validates parentSpaceId and tailnetId fail-closed and preserves them."""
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
        runtime = cell_runtime(app)
        assert runtime is not None

        ok_space = org_key("sub-ok").removeprefix("group-")
        org_state.begin_org_create(
            app.mobe_home,
            org=org_key("sub-ok"),
            node_id="node-a",
            owner=f"user:{ALICE_OWNER}",
            started_at="2026-11-23T00:00:00Z",
            parent=org_key("root"),
            parent_space_id=root_space,
            tailnet_id=root_space,
        )
        org_state.update_org_create(
            app.mobe_home, org_key("sub-ok"), directory_space_id=ok_space
        )
        facade.create_space(org_key("sub-ok"), space_id=ok_space)

        preview_ok = ipc_org_repair(app, {"org": org_key("sub-ok")})
        assert len(preview_ok["candidates"]) == 1
        cand_ok = preview_ok["candidates"][0]
        assert cand_ok["repairable"] is True
        assert cand_ok["parent"] == org_key("root")
        assert cand_ok["parentSpaceId"] == root_space
        assert cand_ok["tailnetId"] == root_space

        applied_ok = ipc_org_repair(app, {"org": org_key("sub-ok"), "apply": True})
        assert len(applied_ok["repaired"]) == 1
        assert applied_ok["repaired"][0]["parent"] == org_key("root")
        assert applied_ok["repaired"][0]["parentSpaceId"] == root_space
        assert applied_ok["repaired"][0]["tailnetId"] == root_space

        stale_parent_space = str(uuid.uuid4())
        stale_space = org_key("sub-stale").removeprefix("group-")
        org_state.begin_org_create(
            app.mobe_home,
            org=org_key("sub-stale"),
            node_id="node-a",
            owner=f"user:{ALICE_OWNER}",
            started_at="2026-11-23T00:00:00Z",
            parent=org_key("root"),
            parent_space_id=stale_parent_space,
            tailnet_id=root_space,
        )
        org_state.update_org_create(
            app.mobe_home, org_key("sub-stale"), directory_space_id=stale_space
        )
        facade.create_space(org_key("sub-stale"), space_id=stale_space)

        preview_stale = ipc_org_repair(app, {"org": org_key("sub-stale")})
        cand_stale = preview_stale["candidates"][0]
        assert cand_stale["repairable"] is False
        assert cand_stale["parent"] == org_key("root")
        assert cand_stale["parentSpaceId"] == stale_parent_space
        assert cand_stale["tailnetId"] == root_space
        assert isinstance(cand_stale.get("error"), str) and cand_stale["error"]
        assert ipc_org_repair(app, {"org": org_key("sub-stale"), "apply": True})["repaired"] == []
        assert (
            runtime.lookup(keyed_cell_id("org", runtime.identity.authority, stale_space))
            is None
        )
        assert not any(sp.name == org_key("sub-stale") + "-acl" for sp in facade.spaces())
        with pytest.raises(DaemonRequestError) as stale_err:
            ipc_org_create(app, create_params(org_key("sub-stale")))
        assert stale_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        missing_psid_space = org_key("sub-missing-psid").removeprefix("group-")
        org_state.begin_org_create(
            app.mobe_home,
            org=org_key("sub-missing-psid"),
            node_id="node-a",
            owner=f"user:{ALICE_OWNER}",
            started_at="2026-11-23T00:00:00Z",
            parent=org_key("root"),
            tailnet_id=root_space,
        )
        org_state.update_org_create(
            app.mobe_home,
            org_key("sub-missing-psid"),
            directory_space_id=missing_psid_space,
        )
        facade.create_space(org_key("sub-missing-psid"), space_id=missing_psid_space)

        preview_missing = ipc_org_repair(app, {"org": org_key("sub-missing-psid")})
        cand_missing = preview_missing["candidates"][0]
        assert cand_missing["repairable"] is False
        assert cand_missing["parent"] == org_key("root")
        assert cand_missing["parentSpaceId"] is None
        assert cand_missing["tailnetId"] == root_space
        assert isinstance(cand_missing.get("error"), str) and cand_missing["error"]
        assert (
            ipc_org_repair(app, {"org": org_key("sub-missing-psid"), "apply": True})["repaired"]
            == []
        )
        assert (
            runtime.lookup(
                keyed_cell_id("org", runtime.identity.authority, missing_psid_space)
            )
            is None
        )
        with pytest.raises(DaemonRequestError) as missing_err:
            ipc_org_create(app, create_params(org_key("sub-missing-psid")))
        assert missing_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        other_space = str(uuid.uuid4())
        bad_tailnet_space = org_key("sub-bad-tailnet").removeprefix("group-")
        org_state.begin_org_create(
            app.mobe_home,
            org=org_key("sub-bad-tailnet"),
            node_id="node-a",
            owner=f"user:{ALICE_OWNER}",
            started_at="2026-11-23T00:00:00Z",
            parent=org_key("root"),
            parent_space_id=root_space,
            tailnet_id=other_space,
        )
        org_state.update_org_create(
            app.mobe_home,
            org_key("sub-bad-tailnet"),
            directory_space_id=bad_tailnet_space,
        )
        facade.create_space(org_key("sub-bad-tailnet"), space_id=bad_tailnet_space)

        preview_bad = ipc_org_repair(app, {"org": org_key("sub-bad-tailnet")})
        cand_bad = preview_bad["candidates"][0]
        assert cand_bad["repairable"] is False
        assert cand_bad["parent"] == org_key("root")
        assert cand_bad["parentSpaceId"] == root_space
        assert cand_bad["tailnetId"] == other_space
        assert isinstance(cand_bad.get("error"), str) and cand_bad["error"]
        assert (
            ipc_org_repair(app, {"org": org_key("sub-bad-tailnet"), "apply": True})["repaired"]
            == []
        )
        assert (
            runtime.lookup(
                keyed_cell_id("org", runtime.identity.authority, bad_tailnet_space)
            )
            is None
        )
        with pytest.raises(DaemonRequestError) as bad_err:
            ipc_org_create(app, create_params(org_key("sub-bad-tailnet")))
        assert bad_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    finally:
        app.close()


def test_root_org_tailnet_invariant_enforced_in_network_and_cell_resolution(
    tmp_path: Path,
) -> None:
    """P1-4: root org must satisfy tailnetId == spaceId across metadata, cell, and sidecar."""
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
        other = ipc_org_create(app, create_params(org_key("other")))
        other_space = other["spaceId"]

        facade = app._require_orgfs_runtime().facade
        OrgFsDirectoryStore(facade).put_org_meta(
            org_key("root"), {"state": "active", "tailnetId": other_space}
        )

        with pytest.raises(DaemonRequestError) as meta_err:
            ipc_org_create(app, create_params(org_key("child-meta"), org_key("root")))
        assert meta_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        app.network_isolated = True
        with pytest.raises(DaemonRequestError) as isolated_err:
            ipc_org_create(app, create_params(org_key("child-meta"), org_key("root")))
        assert isolated_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        app.network_isolated = False
        facade.write_text(root_space, ORG_META_DOC, '{"state":"active"}')

        runtime = cell_runtime(app)
        assert runtime is not None
        root_cell = runtime.lookup(keyed_cell_id("org", runtime.identity.authority, root_space))
        assert root_cell is not None

        class _TamperedCell:
            def __init__(self, inner: Any) -> None:
                self._inner = inner
                self.cell_id = inner.cell_id
                self.authority = inner.authority
                self.retired = inner.retired

            def param(self, key: str) -> Any:
                if key == "org.tailnet":
                    return other_space
                return self._inner.param(key)

        class _TamperedRuntime:
            def __init__(self, inner: Any) -> None:
                self._inner = inner
                self.identity = inner.identity

            def lookup(self, cell_id: str) -> Any:
                if cell_id == root_cell.cell_id:
                    return _TamperedCell(root_cell)
                return self._inner.lookup(cell_id)

        with pytest.raises(OrgNetworkError) as cell_err:
            resolve_org_parent_param(
                app,
                runtime=_TamperedRuntime(runtime),
                org="group-child-cell",
                space_id=str(uuid.uuid4()),
                parent_org=org_key("root"),
            )
        assert cell_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        with pytest.raises(OrgNetworkError) as hint_err:
            resolve_org_parent_param(
                app,
                runtime=runtime,
                org="group-child-hint",
                space_id=str(uuid.uuid4()),
                parent_org=org_key("root"),
                tailnet_hint=other_space,
            )
        assert hint_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        sidecar.tailnets.pop(root_space, None)
        with pytest.raises(OrgNetworkError) as sidecar_err:
            resolve_org_parent_param(
                app,
                runtime=runtime,
                org="group-child-sidecar",
                space_id=str(uuid.uuid4()),
                parent_org=org_key("root"),
            )
        assert sidecar_err.value.code == "MEMBERSHIP_NOT_INITIALIZED"
    finally:
        app.close()
