# Decision record (org-network-membership slice 3, 2026-12-11):
# - Exercises the leaving-device 4-step orchestration through normal entry
#   points: self-authored leave record with membership generation and
#   operationId, single publish to connected peers, replica discard + leftOrgs,
#   Zenoh detach before tailnet-forget {left: true}.
# - Covers resume with existing orgfs-pending journals (before and after an
#   already completed forget, pre-slice-3 journals without targetKind, and
#   inherited non-destruction), root exclusive vs shared with sub-org,
#   sub-org, strict FakeMembershipSidecar left:true rules, authority refusal,
#   and org deletion.
"""Focused tests for slice 3 org.leave orchestration, resume, and target matrix."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.directory import (
    OrgFsDirectoryStore,
    leave_request_admitted,
)
from mobe.core.domain.cells.kinds.org.network.ipc import (
    _build_service,
    ipc_org_create,
    ipc_org_delete,
    ipc_org_invite,
    ipc_org_join,
    ipc_org_leave,
    ipc_org_list,
)
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.services.tailnet import receipt_path
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import LocalReferences, Op
from mobe.kernel import DaemonRequestError

from tests.daemon.org.cell_actor.replica_support import link_replicas
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    ALICE_OWNER,
    ALICE_UID,
    BOB_DEVICE_UID,
    BOB_OWNER,
    BOB_UID,
    _OrgApp,
)
from tests.support.tailnet_membership import FakeMembershipSidecar
from tests.support.org_keys import create_params, org_key


def _leave_journal_path(home: Path, org: str) -> Path:
    digest = hashlib.sha256(org.encode()).hexdigest()
    return home / "state" / "org" / "member-leave" / f"{digest}.json"


def _make_pair(tmp_path: Path):
    owner = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
    )
    runtime = OrgFsRuntime(
        tmp_path / "home-node-b" / "state",
        node_id="node-b",
        author=f"user:{BOB_OWNER}",
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    bob = _OrgApp(
        tmp_path,
        owner=BOB_OWNER,
        user_id=BOB_UID,
        node_id="node-b",
        device_uid=BOB_DEVICE_UID,
        runtime=runtime,
        sidecar=owner._forwarding_supervisor.for_device(BOB_OWNER, "node-b"),
    )
    return owner, bob, runtime


def test_normal_leave_writes_admitted_record_publishes_once_discards_and_detaches_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirming root-exclusive org.leave executes all four steps in order with single publish."""
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        org = org_key("acme")
        created = ipc_org_create(owner, create_params(org))
        space_id = created["spaceId"]
        invite = ipc_org_invite(owner, {"org": org})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})

        owner_fs = owner._require_orgfs_runtime().facade
        expected_added_at = next(
            row.added_at
            for row in owner_fs.members(space_id)
            if row.user == f"user:{BOB_OWNER}"
        )
        timeline: list[tuple[str, Any]] = []
        published_docs: list[str] = []

        class _RecordingSync:
            def publish(self, doc_id: str, update: bytes, vector: bytes) -> None:
                published_docs.append(doc_id)
                timeline.append(("publish", doc_id))

        runtime.facade.attach_sync(space_id, _RecordingSync())

        orig_discard = runtime.discard_member_replicas

        def recording_discard(*args, **kwargs):
            timeline.append(("discard", args[0]))
            return orig_discard(*args, **kwargs)

        def recording_detach(tailnet_id: str) -> None:
            assert org in ipc_org_list(bob, {})["leftOrgs"]
            timeline.append(("detach-zenoh", tailnet_id))

        orig_rpc = bob._forwarding_supervisor.membership_request

        def recording_rpc(op: str, params: dict[str, Any], **kwargs):
            if op == "tailnet-forget":
                timeline.append(("tailnet-forget", dict(params)))
            return orig_rpc(op, params, **kwargs)

        monkeypatch.setattr(runtime, "discard_member_replicas", recording_discard)
        monkeypatch.setattr(bob, "_detach_zenoh_tailnet", recording_detach, raising=False)
        monkeypatch.setattr(bob._forwarding_supervisor, "membership_request", recording_rpc)

        preview = ipc_org_leave(bob, {"org": org})
        assert preview["phase"] == "pending-confirmation"
        assert preview["tailnetUnchanged"] is False
        assert preview["deviceIds"] == ["node-b"]

        receipt = ipc_org_leave(
            bob,
            {
                "org": org,
                "confirmed": True,
                "operationId": preview["operationId"],
                "deviceIds": preview["deviceIds"],
            },
        )
        assert receipt["phase"] == "complete"
        assert receipt["tailnetUnchanged"] is False
        assert len(published_docs) >= 1
        assert [event for event, _ in timeline if event != "publish"] == [
            "discard",
            "detach-zenoh",
            "tailnet-forget",
        ]
        first_publish = next(i for i, (event, _) in enumerate(timeline) if event == "publish")
        discard_idx = next(i for i, (event, _) in enumerate(timeline) if event == "discard")
        assert first_publish < discard_idx
        forget_payload = next(data for event, data in timeline if event == "tailnet-forget")
        assert forget_payload == {
            "operationId": preview["operationId"],
            "tailnetId": space_id,
            "left": True,
        }

        owner_store = OrgFsDirectoryStore(owner_fs)
        requests = owner_store.list_leave_requests(org)
        assert set(requests) == {BOB_OWNER}
        leave_doc = requests[BOB_OWNER]
        assert leave_doc["org"] == org
        assert leave_doc["user"] == BOB_OWNER
        assert leave_doc["deviceId"] == "node-b"
        assert leave_doc["memberAddedAt"] == expected_added_at
        assert leave_doc["operationId"] == preview["operationId"]
        assert isinstance(leave_doc["requestedAt"], str) and leave_doc["requestedAt"]
        assert leave_request_admitted(owner_store, lambda *_a, **_k: None, org, BOB_OWNER) is True

        bob_status = bob._forwarding_supervisor.membership_request("membership-status", {})
        assert all(row["tailnetId"] != space_id for row in bob_status["tailnets"])
        owner_status = owner._forwarding_supervisor.membership_request("membership-status", {})
        assert any(row["tailnetId"] == space_id for row in owner_status["tailnets"])
        assert not receipt_path(bob.mobe_home, space_id).exists()
        assert not [path for path in bob.mobe_home.rglob("*") if "outbox" in path.name or "queue" in path.name]
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_resume_pending_journal_recovers_after_forget_failure_and_missing_sidecar_membership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeating exact confirmation resumes pending leave across transient failure or already-completed forget."""
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        org = org_key("acme")
        created = ipc_org_create(owner, create_params(org))
        space_id = created["spaceId"]
        invite = ipc_org_invite(owner, {"org": org})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})

        preview = ipc_org_leave(bob, {"org": org})
        confirm = {
            "org": org,
            "confirmed": True,
            "operationId": preview["operationId"],
            "deviceIds": preview["deviceIds"],
        }
        detach_calls: list[str] = []
        monkeypatch.setattr(bob, "_detach_zenoh_tailnet", detach_calls.append, raising=False)

        with monkeypatch.context() as fail_once:
            fail_once.setitem(
                bob._forwarding_supervisor.failures,
                "tailnet-forget",
                "MEMBERSHIP_SIDECAR_TIMEOUT",
            )
            with pytest.raises(DaemonRequestError) as timeout_err:
                ipc_org_leave(bob, confirm)
            assert timeout_err.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"

        journal = json.loads(_leave_journal_path(bob.mobe_home, org).read_text("utf-8"))
        assert journal["receipt"]["phase"] == "orgfs-pending"
        assert not any(space.space_id == space_id for space in runtime.facade.spaces())

        bob._forwarding_supervisor.membership_request(
            "tailnet-forget",
            {"operationId": "prior-forget", "tailnetId": space_id, "left": True},
        )
        resumed = ipc_org_leave(bob, confirm)
        assert resumed["phase"] == "complete"
        assert resumed["tailnetUnchanged"] is False
        assert len(detach_calls) == 2
        assert ipc_org_leave(bob, confirm) == resumed
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_resume_pre_slice3_pending_journal_without_target_kind_detaches_root_tailnet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An existing orgfs-pending root journal without targetKind or ownsNetwork still resumes and detaches."""
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        org = org_key("acme")
        created = ipc_org_create(owner, create_params(org))
        space_id = created["spaceId"]
        invite = ipc_org_invite(owner, {"org": org})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})

        preview = ipc_org_leave(bob, {"org": org})
        path = _leave_journal_path(bob.mobe_home, org)
        saved = json.loads(path.read_text("utf-8"))
        assert "targetKind" not in saved["binding"]
        assert saved["binding"]["ownsNetwork"] is True
        saved["receipt"]["phase"] = "orgfs-pending"
        saved["receipt"]["confirmed"] = True
        saved["receipt"]["tailnetUnchanged"] = True
        saved["binding"].pop("ownsNetwork", None)
        path.write_text(json.dumps(saved), encoding="utf-8")

        detached: list[str] = []
        monkeypatch.setattr(bob, "_detach_zenoh_tailnet", detached.append, raising=False)
        receipt = ipc_org_leave(
            bob,
            {
                "org": org,
                "confirmed": True,
                "operationId": preview["operationId"],
                "deviceIds": preview["deviceIds"],
            },
        )
        assert receipt["phase"] == "complete"
        assert receipt["tailnetUnchanged"] is False
        assert detached == [space_id]
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_resume_pending_inherited_journal_and_incomplete_inherited_metadata_never_destroy_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pending inherited leave replay and same-ID inherited metadata remain non-owning and keep parent safe."""
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        root_created = ipc_org_create(owner, create_params(org_key("root")))
        root_space = root_created["spaceId"]
        root_inv = ipc_org_invite(owner, {"org": org_key("root")})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": root_inv["link"]})

        dept_created = ipc_org_create(owner, create_params(org_key("dept"), org_key("root")))
        dept_space = dept_created["spaceId"]
        dept_inv = ipc_org_invite(owner, {"org": org_key("dept")})
        ipc_org_join(bob, {"link": dept_inv["link"]})

        dept_preview = ipc_org_leave(bob, {"org": org_key("dept")})
        path = _leave_journal_path(bob.mobe_home, org_key("dept"))
        saved = json.loads(path.read_text("utf-8"))
        assert "targetKind" not in saved["binding"]
        assert saved["binding"]["ownsNetwork"] is False
        saved["receipt"]["phase"] = "orgfs-pending"
        saved["receipt"]["confirmed"] = True
        saved["binding"].pop("ownsNetwork", None)
        path.write_text(json.dumps(saved), encoding="utf-8")

        detached: list[str] = []
        monkeypatch.setattr(bob, "_detach_zenoh_tailnet", detached.append, raising=False)
        resumed = ipc_org_leave(
            bob,
            {
                "org": org_key("dept"),
                "confirmed": True,
                "operationId": dept_preview["operationId"],
                "deviceIds": dept_preview["deviceIds"],
            },
        )
        assert resumed["phase"] == "complete"
        assert resumed["tailnetUnchanged"] is True
        assert detached == []
        assert not any(op == "tailnet-forget" for op, _ in bob._forwarding_supervisor.calls)
        bob_status = bob._forwarding_supervisor.membership_request("membership-status", {})
        assert any(row["tailnetId"] == root_space for row in bob_status["tailnets"])

        service = _build_service(bob)
        incomplete_same_id = service._resolve_leave_target(
            org_key("dept"),
            space_id=dept_space,
            parent_org=org_key("root"),
            tailnet_id=dept_space,
        )
        assert incomplete_same_id.owns_network is False
        assert incomplete_same_id.tailnet_id == ""
        no_forget = service._tailnet_port().leave(
            incomplete_same_id,
            "local",
            LocalReferences(),
            Op(operation_id="op-incomplete-inherited"),
        )
        assert no_forget.tailnet_unchanged is True
        assert no_forget.tailnet_forgotten is False
        assert not any(op == "tailnet-forget" for op, _ in bob._forwarding_supervisor.calls)
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_old_equal_id_inherited_pending_journal_pre_discard_crash_and_post_discard_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Old equal-ID inherited orgfs-pending journals stay non-owning across discard and post-discard resume."""
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        root_created = ipc_org_create(owner, create_params(org_key("root")))
        root_space = root_created["spaceId"]
        root_inv = ipc_org_invite(owner, {"org": org_key("root")})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": root_inv["link"]})

        dept_created = ipc_org_create(owner, create_params(org_key("dept"), org_key("root")))
        dept_space = dept_created["spaceId"]
        dept_inv = ipc_org_invite(owner, {"org": org_key("dept")})
        ipc_org_join(bob, {"link": dept_inv["link"]})

        owner._forwarding_supervisor.seed(
            dept_space,
            members=[owner._forwarding_supervisor.local, bob._forwarding_supervisor.local],
        )

        dept_preview = ipc_org_leave(bob, {"org": org_key("dept")})
        path = _leave_journal_path(bob.mobe_home, org_key("dept"))
        saved = json.loads(path.read_text("utf-8"))
        saved["receipt"]["phase"] = "orgfs-pending"
        saved["receipt"]["confirmed"] = True
        saved["receipt"]["spaceId"] = dept_space
        saved["receipt"]["tailnetId"] = dept_space
        saved["receipt"]["tailnetUnchanged"] = True
        saved["binding"].pop("ownsNetwork", None)
        saved["binding"].pop("targetKind", None)
        path.write_text(json.dumps(saved), encoding="utf-8")

        detached: list[str] = []
        monkeypatch.setattr(bob, "_detach_zenoh_tailnet", detached.append, raising=False)
        confirm = {
            "org": org_key("dept"),
            "confirmed": True,
            "operationId": dept_preview["operationId"],
            "deviceIds": dept_preview["deviceIds"],
        }

        from mobe.core.domain.cells.kinds.org.network.lifecycle import leave as leave_mod

        orig_add_left = leave_mod.add_left_org
        crashed = {"done": False}

        def fail_once_after_discard(home: Path, org_name: str) -> None:
            if not crashed["done"]:
                crashed["done"] = True
                raise RuntimeError("simulated crash after replica discard")
            orig_add_left(home, org_name)

        with monkeypatch.context() as crash_ctx:
            crash_ctx.setattr(leave_mod, "add_left_org", fail_once_after_discard)
            with pytest.raises(RuntimeError, match="simulated crash after replica discard"):
                ipc_org_leave(bob, confirm)

        assert not any(space.space_id == dept_space for space in runtime.facade.spaces())
        persisted_mid = json.loads(path.read_text("utf-8"))
        assert persisted_mid["receipt"]["phase"] == "orgfs-pending"
        assert persisted_mid["binding"]["ownsNetwork"] is False

        resumed = ipc_org_leave(bob, confirm)
        assert resumed["phase"] == "complete"
        assert resumed["tailnetUnchanged"] is True
        assert detached == []
        assert not any(op == "tailnet-forget" for op, _ in bob._forwarding_supervisor.calls)
        mid_status = bob._forwarding_supervisor.membership_request("membership-status", {})
        assert {row["tailnetId"] for row in mid_status["tailnets"]} >= {root_space, dept_space}

        dept2_created = ipc_org_create(owner, create_params(org_key("dept2"), org_key("root")))
        dept2_space = dept2_created["spaceId"]
        dept2_inv = ipc_org_invite(owner, {"org": org_key("dept2")})
        ipc_org_join(bob, {"link": dept2_inv["link"]})
        owner._forwarding_supervisor.seed(
            dept2_space,
            members=[owner._forwarding_supervisor.local, bob._forwarding_supervisor.local],
        )

        dept2_preview = ipc_org_leave(bob, {"org": org_key("dept2")})
        dept2_path = _leave_journal_path(bob.mobe_home, org_key("dept2"))
        dept2_saved = json.loads(dept2_path.read_text("utf-8"))
        runtime.discard_member_replicas(
            org_key("dept2"),
            dept2_space,
            dept2_saved["binding"]["aclId"],
            expected_owner=dept2_saved["binding"]["spaceOwner"],
            operation_id=dept2_preview["operationId"],
        )
        assert not any(space.space_id == dept2_space for space in runtime.facade.spaces())

        legacy_post_discard = {
            "receipt": {
                **dept2_saved["receipt"],
                "spaceId": dept2_space,
                "tailnetId": dept2_space,
                "phase": "orgfs-pending",
                "confirmed": True,
                "tailnetUnchanged": True,
            },
            "binding": {
                **dept2_saved["binding"],
                "targetKind": "sub",
            },
        }
        legacy_post_discard["binding"].pop("ownsNetwork", None)
        dept2_path.write_text(json.dumps(legacy_post_discard), encoding="utf-8")

        resumed_legacy = ipc_org_leave(
            bob,
            {
                "org": org_key("dept2"),
                "confirmed": True,
                "operationId": dept2_preview["operationId"],
                "deviceIds": dept2_preview["deviceIds"],
            },
        )
        assert resumed_legacy["phase"] == "complete"
        assert resumed_legacy["tailnetUnchanged"] is True
        assert detached == []
        assert not any(op == "tailnet-forget" for op, _ in bob._forwarding_supervisor.calls)
        after_status = bob._forwarding_supervisor.membership_request("membership-status", {})
        assert {row["tailnetId"] for row in after_status["tailnets"]} >= {
            root_space,
            dept_space,
            dept2_space,
        }
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_old_slice3_root_pending_journal_post_discard_resume_forgets_root_tailnet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An already-discarded legacy slice-3 root orgfs-pending journal still resumes and forgets the root tailnet."""
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        org = org_key("acme")
        created = ipc_org_create(owner, create_params(org))
        space_id = created["spaceId"]
        invite = ipc_org_invite(owner, {"org": org})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})

        preview = ipc_org_leave(bob, {"org": org})
        path = _leave_journal_path(bob.mobe_home, org)
        saved = json.loads(path.read_text("utf-8"))
        runtime.discard_member_replicas(
            org,
            space_id,
            saved["binding"]["aclId"],
            expected_owner=saved["binding"]["spaceOwner"],
            operation_id=preview["operationId"],
        )
        assert not any(space.space_id == space_id for space in runtime.facade.spaces())

        saved["receipt"]["phase"] = "orgfs-pending"
        saved["receipt"]["confirmed"] = True
        saved["receipt"]["tailnetUnchanged"] = True
        saved["binding"].pop("ownsNetwork", None)
        saved["binding"]["targetKind"] = "root"
        path.write_text(json.dumps(saved), encoding="utf-8")

        detached: list[str] = []
        monkeypatch.setattr(bob, "_detach_zenoh_tailnet", detached.append, raising=False)
        resumed = ipc_org_leave(
            bob,
            {
                "org": org,
                "confirmed": True,
                "operationId": preview["operationId"],
                "deviceIds": preview["deviceIds"],
            },
        )
        assert resumed["phase"] == "complete"
        assert resumed["tailnetUnchanged"] is False
        assert detached == [space_id]
        assert any(
            op == "tailnet-forget" and params.get("tailnetId") == space_id and params.get("left") is True
            for op, params in bob._forwarding_supervisor.calls
        )
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_pre_leave_references_root_shared_sub_org_and_stale_rebind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers root shared with sub-org, sub-org leave, and stale confirmation on reference change."""
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        root_created = ipc_org_create(owner, create_params(org_key("root")))
        root_space = root_created["spaceId"]
        root_inv = ipc_org_invite(owner, {"org": org_key("root")})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": root_inv["link"]})

        ipc_org_create(owner, create_params(org_key("dept"), org_key("root")))
        dept_inv = ipc_org_invite(owner, {"org": org_key("dept")})
        ipc_org_join(bob, {"link": dept_inv["link"]})

        detached: list[str] = []
        monkeypatch.setattr(bob, "_detach_zenoh_tailnet", detached.append, raising=False)

        shared_preview = ipc_org_leave(bob, {"org": org_key("root")})
        assert shared_preview["tailnetUnchanged"] is True

        dept_preview = ipc_org_leave(bob, {"org": org_key("dept")})
        assert dept_preview["tailnetUnchanged"] is True
        dept_done = ipc_org_leave(
            bob,
            {
                "org": org_key("dept"),
                "confirmed": True,
                "operationId": dept_preview["operationId"],
                "deviceIds": dept_preview["deviceIds"],
            },
        )
        assert dept_done["phase"] == "complete"
        assert dept_done["tailnetUnchanged"] is True
        assert detached == []
        assert not any(op == "tailnet-forget" for op, _ in bob._forwarding_supervisor.calls)

        with pytest.raises(DaemonRequestError) as stale:
            ipc_org_leave(
                bob,
                {
                    "org": org_key("root"),
                    "confirmed": True,
                    "operationId": shared_preview["operationId"],
                    "deviceIds": shared_preview["deviceIds"],
                },
            )
        assert stale.value.code == "REMOVAL_CONFIRMATION_STALE"

        exclusive_preview = ipc_org_leave(bob, {"org": org_key("root")})
        assert exclusive_preview["tailnetUnchanged"] is False
        exclusive_done = ipc_org_leave(
            bob,
            {
                "org": org_key("root"),
                "confirmed": True,
                "operationId": exclusive_preview["operationId"],
                "deviceIds": exclusive_preview["deviceIds"],
            },
        )
        assert exclusive_done["phase"] == "complete"
        assert exclusive_done["tailnetUnchanged"] is False
        assert detached == [root_space]
        assert any(
            op == "tailnet-forget" and params.get("left") is True
            for op, params in bob._forwarding_supervisor.calls
        )
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_authority_refusal_and_org_deletion_path_preserved(tmp_path: Path) -> None:
    """Owner/authority leave stays refused and deleted-org leave keeps orgDeleted:true."""
    owner, bob, runtime = _make_pair(tmp_path)
    try:
        org = org_key("del")
        created = ipc_org_create(owner, create_params(org))
        space_id = created["spaceId"]
        invite = ipc_org_invite(owner, {"org": org})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})

        with pytest.raises(DaemonRequestError) as refused:
            ipc_org_leave(owner, {"org": org})
        assert refused.value.code == "LAST_AUTHORITY_REFUSED"

        del_preview = ipc_org_delete(owner, {"org": org})
        del_done = ipc_org_delete(
            owner,
            {"org": org, "confirmed": True, "operationId": del_preview["operationId"]},
        )
        assert del_done["phase"] == "complete"

        departed = ipc_org_leave(bob, {"org": org, "confirmed": True})
        assert departed["phase"] == "complete"
        assert departed["reason"] == "org-deleted"
        forgets = [
            params for op, params in bob._forwarding_supervisor.calls if op == "tailnet-forget"
        ]
        assert any(params.get("orgDeleted") is True and params.get("tailnetId") == space_id for params in forgets)
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_strict_python_sidecar_fake_tailnet_forget_left_and_retired_notice() -> None:
    """FakeMembershipSidecar accepts left:true for non-authority, refuses authority/bad fields and retired notice."""
    authority = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    peer = authority.for_device(BOB_OWNER, "node-b")
    authority.seed("tn-1", members=[authority.local, peer.local])

    with pytest.raises(ForwardingSidecarError) as bad_notice:
        peer.membership_request("org-leave-notice", {"tailnetId": "tn-1", "spaceId": "tn-1"})
    assert bad_notice.value.code == "BAD_REQUEST"

    with pytest.raises(ForwardingSidecarError) as bad_flag:
        peer.membership_request(
            "tailnet-forget", {"operationId": "op-bad", "tailnetId": "tn-1", "left": "yes"}
        )
    assert bad_flag.value.code == "BAD_REQUEST"

    with pytest.raises(ForwardingSidecarError) as extra_field:
        peer.membership_request(
            "tailnet-forget",
            {"operationId": "op-extra", "tailnetId": "tn-1", "left": True, "extra": 1},
        )
    assert extra_field.value.code == "BAD_REQUEST"

    with pytest.raises(ForwardingSidecarError) as no_flag:
        peer.membership_request("tailnet-forget", {"operationId": "op-none", "tailnetId": "tn-1"})
    assert no_flag.value.code == "CONFIRMATION_REQUIRED"

    with pytest.raises(ForwardingSidecarError) as auth_refused:
        authority.membership_request(
            "tailnet-forget", {"operationId": "op-auth", "tailnetId": "tn-1", "left": True}
        )
    assert auth_refused.value.code == "LAST_AUTHORITY_REFUSED"

    forgotten = peer.membership_request(
        "tailnet-forget", {"operationId": "op-bob", "tailnetId": "tn-1", "left": True}
    )
    assert forgotten == {"tailnetId": "tn-1", "forgotten": True}
    assert peer.membership_request("membership-status", {})["tailnets"] == []
    assert [row["tailnetId"] for row in authority.membership_request("membership-status", {})["tailnets"]] == [
        "tn-1"
    ]
    with pytest.raises(ForwardingSidecarError) as missing:
        peer.membership_request(
            "tailnet-forget", {"operationId": "op-bob-2", "tailnetId": "tn-1", "left": True}
        )
    assert missing.value.code == "MEMBERSHIP_NOT_INITIALIZED"
