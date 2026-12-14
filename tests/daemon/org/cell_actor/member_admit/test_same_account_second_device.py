# Decision record (KP-365 red-first ordinary-org Python admission tests, 2026-12-14):
# - Pins authority-owner root, existing non-owner root, inherited child org,
#   and retry idempotency on precheck_org_member_admission, admit_org_member,
#   and reconcile_invitations using ordinary-org fixtures.
# - Verifies existing OrgFS seats/roles/grants stay untouched and withdrawal of
#   a second-device invite never removes a pre-existing OrgFS seat.
# - Preserves negative controls: unbound invites, different verified UIDs,
#   unproven unbound seats, wrong peer/generation, and sibling/non-root spaces
#   all fail closed.
"""KP-365 red-first tests for same-account second device admission on ordinary orgs."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import threading
from typing import Any

import pytest

from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
from mobe.core.domain.cells.kinds.org.network.ipc import _org_actors, ipc_org_delete, ipc_org_remove
from mobe.core.domain.cells.kinds.org.network.request import store as mailbox_store
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.kernel import DaemonRequestError
from mobe.identity import ORG_META_DOC

from mobe.core.app.application.netendpoints.org_admission import (
    admit_org_member,
    precheck_org_member_admission,
)
from mobe.core.app.application.netendpoints.reconciliation import reconcile_invitations
from mobe.core.domain.cells.kinds.org.network.request.store import read_issuance_state, write_issuance_state
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER, ALICE_UID
from tests.support.tailnet_membership import FakeMembershipSidecar, key, member

from .test_member_admit_callback import (
    BOB_UID,
    CAROL_UID,
    _active_modes,
    _close_app,
    _create_bound_org,
    _make_app,
    _row,
)


def _wire_sidecar(
    app: Any,
    sidecar: FakeMembershipSidecar,
    decisions: list[dict[str, Any]],
    withdrawn_calls: list[dict[str, Any]],
) -> None:
    original = sidecar.membership_request

    def request(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        if op == "invite-decisions":
            return {"decisions": [dict(item) for item in decisions], "next": ""}
        if op == "invite-withdraw":
            withdrawn_calls.append(dict(params))
            for item in decisions:
                if item["inviteId"] == params["inviteId"]:
                    item["state"] = "withdrawn"
                    return {k: v for k, v in item.items() if k != "boundSubject"} | {
                        "withdrawn": True,
                        "consumed": bool(item.get("deviceId")),
                    }
            raise AssertionError(f"unknown inviteId {params['inviteId']!r}")
        return original(op, params, timeout=timeout)

    sidecar.membership_request = request
    app._forwarding_supervisor = sidecar
    app._tailnet_service._rpc.request = lambda op, params, *, deadline: sidecar.membership_request(
        op, params, timeout=deadline
    )


def _record_issuance(
    app: Any,
    *,
    root: str,
    space_id: str,
    invite_id: str,
    generation: str,
    sub: str,
    owner: str,
    peer: str,
    acl: str | None = None,
    uncertain: bool = False,
) -> None:
    seat = None
    if acl:
        fs = app._orgfs_runtime.facade
        principal = f"user:{owner}"
        directory_row, acl_row = (None, None) if owner == ALICE_OWNER else (
            _row(fs, space_id, principal), _row(fs, acl, principal),
        )
        seat = {
            "spaceId": space_id, "aclSpaceId": acl, "sub": sub,
            "principal": principal, "authority": f"user:{ALICE_OWNER}",
            "dirAddedAt": directory_row.added_at if directory_row else None,
            "aclAddedAt": acl_row.added_at if acl_row else None,
        }
    write_issuance_state(
        app.mobe_home,
        {
            "spaceId": space_id,
            "tailnetId": root,
            "storedInviteId": None if uncertain else invite_id,
            "operationId": generation,
            "sub": sub,
            "preferredUsername": owner,
            "devicePublicKey": peer,
            "inviteStored": not uncertain,
            "token": f"tok-{invite_id}",
            "tokenDigest": f"dig-{invite_id}",
            "expiresAtMs": 1797220800000 if uncertain else 1,
            "aclSpaceId": acl,
            "seatVersion": seat,
        },
    )


def _decision(
    *,
    root: str,
    space_id: str,
    invite_id: str,
    generation: str,
    owner: str,
    device: dict[str, Any],
    peer: str,
    bound_subject: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "inviteId": invite_id,
        "generation": generation,
        "tailnetId": root,
        "spaceId": space_id,
        "state": "redeemed",
        "owner": owner,
        "deviceId": device["deviceId"],
        "peer": peer,
        "masterPublic": device["masterPublic"],
        "serverPublic": device["serverPublic"],
    }
    if bound_subject is not None:
        row["boundSubject"] = bound_subject
    return row


def test_authority_owner_second_device_root_child_and_retry(tmp_path: Path) -> None:
    """Authority owner's second device passes precheck and reconciliation on root and child."""
    app = _make_app(tmp_path, store_dir=tmp_path / "orgfs-store")
    try:
        fs = app._orgfs_runtime.facade
        root, root_acl = _create_bound_org(app, "group-kp365-owner")
        child, child_acl = _create_bound_org(
            app,
            "group-kp365-owner-child",
            parent="group-kp365-owner",
            parent_space_id=root,
            tailnet_id=root,
        )
        sibling, sibling_acl = _create_bound_org(
            app,
            "group-kp365-owner-sibling",
            parent="group-kp365-owner",
            parent_space_id=root,
            tailnet_id=root,
        )

        assert (
            precheck_org_member_admission(
                app, tailnet_id=root, space_id=root, owner=ALICE_OWNER, verified_sub=ALICE_UID
            )
            == ""
        )
        assert (
            precheck_org_member_admission(
                app, tailnet_id=root, space_id=child, owner=ALICE_OWNER, verified_sub=ALICE_UID
            )
            == ""
        )

        sidecar = FakeMembershipSidecar(owner=ALICE_OWNER)
        alice2 = member(ALICE_OWNER, "alice-dev-2")
        alice2_peer = key("alice-dev-2-peer")
        alice2["clientPublicByServer"][sidecar.local["serverPublic"]] = alice2_peer
        sidecar.seed(root, members=[sidecar.local, alice2])

        _record_issuance(
            app,
            root=root,
            space_id=root,
            invite_id="inv-01-alice2-root",
            generation="gen-alice2-root",
            acl=root_acl,
            sub=ALICE_UID,
            owner=ALICE_OWNER,
            peer=alice2_peer,
        )
        _record_issuance(
            app,
            root=root,
            space_id=child,
            invite_id="inv-02-alice2-child",
            generation="gen-alice2-child",
            acl=child_acl,
            sub=ALICE_UID,
            owner=ALICE_OWNER,
            peer=alice2_peer,
        )
        decisions = [
            _decision(
                root=root,
                space_id=root,
                invite_id="inv-01-alice2-root",
                generation="gen-alice2-root",
                owner=ALICE_OWNER,
                device=alice2,
                peer=alice2_peer,
                bound_subject=ALICE_UID,
            ),
            _decision(
                root=root,
                space_id=child,
                invite_id="inv-02-alice2-child",
                generation="gen-alice2-child",
                owner=ALICE_OWNER,
                device=alice2,
                peer=alice2_peer,
                bound_subject=ALICE_UID,
            ),
        ]
        withdrawn: list[dict[str, Any]] = []
        _wire_sidecar(app, sidecar, decisions, withdrawn)

        before_root = fs.read_space_members(root)
        before_root_acl = fs.read_space_members(root_acl)
        before_child = fs.read_space_members(child)
        before_child_acl = fs.read_space_members(child_acl)
        before_sibling = fs.read_space_members(sibling)
        before_sibling_acl = fs.read_space_members(sibling_acl)

        reconcile_invitations(app)
        reconcile_invitations(app)

        assert withdrawn == []
        assert sidecar.tailnets[root]["members"]["alice-dev-2"]["state"] == "active"
        assert fs.read_space_members(root) == before_root
        assert fs.read_space_members(root_acl) == before_root_acl
        assert fs.read_space_members(child) == before_child
        assert fs.read_space_members(child_acl) == before_child_acl
        assert fs.read_space_members(sibling) == before_sibling
        assert fs.read_space_members(sibling_acl) == before_sibling_acl
    finally:
        _close_app(app)


def test_reconciliation_withdrawal_requires_committed_child_topology(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        fs = app._orgfs_runtime.facade
        root, _ = _create_bound_org(app, "group-root")
        topology = {"state": "active", "parent": "group-root", "parentSpaceId": root, "tailnetId": root}
        child, acl = _create_bound_org(
            app, "group-child", parent="group-root", parent_space_id=root, tailnet_id=root,
        )
        sidecar = FakeMembershipSidecar(owner=ALICE_OWNER)
        bob = member("bob", "bob-device")
        peer = key("bob-peer")
        bob["clientPublicByServer"][sidecar.local["serverPublic"]] = peer
        sidecar.seed(root, members=[sidecar.local, bob])
        decisions = []
        for sid, label in ((root, "01-root"), (child, "02-child")):
            _record_issuance(app, root=root, space_id=sid, invite_id=label, generation=label, sub=BOB_UID, owner="bob", peer=peer)
            decisions.append(_decision(root=root, space_id=sid, invite_id=label, generation=label, owner="bob", device=bob, peer=peer, bound_subject=BOB_UID))
        withdrawn = []
        _wire_sidecar(app, sidecar, decisions, withdrawn)
        reconcile_invitations(app)
        assert all("user:bob" in _active_modes(fs, sid) for sid in (child, acl))
        _record_issuance(
            app, root=root, space_id=child, invite_id="extra", generation="extra",
            sub=BOB_UID, owner="bob", peer=peer, acl=acl,
        )
        decisions[1]["state"] = "withdrawn"
        identity = ("owner", "deviceId", "peer", "masterPublic", "serverPublic")
        decisions.append({**decisions[1], **dict.fromkeys(identity, ""), "inviteId": "extra", "generation": "extra", "state": "issued"})
        fs.write_text(child, ORG_META_DOC, json.dumps({**topology, "parentSpaceId": acl}))
        reconcile_invitations(app)
        assert withdrawn == []
        assert all("user:bob" in _active_modes(fs, sid) for sid in (child, acl))
        fs.write_text(child, ORG_META_DOC, json.dumps(topology))
        reconcile_invitations(app)
        assert [call["inviteId"] for call in withdrawn] == ["extra"]
        assert all("user:bob" not in _active_modes(fs, sid) for sid in (child, acl))
        assert sidecar.tailnets[root]["members"]["bob-device"]["state"] == "active"
    finally:
        _close_app(app)


def test_existing_non_owner_second_device_root_child_retry_and_seat_preservation(
    tmp_path: Path,
) -> None:
    """Existing bound non-owner member attaches a second device without mutating or removing seats."""
    app = _make_app(tmp_path, store_dir=tmp_path / "orgfs-store")
    try:
        fs = app._orgfs_runtime.facade
        root, root_acl = _create_bound_org(app, "group-kp365-member")
        child, child_acl = _create_bound_org(
            app,
            "group-kp365-member-child",
            parent="group-kp365-member",
            parent_space_id=root,
            tailnet_id=root,
        )
        sibling, sibling_acl = _create_bound_org(
            app,
            "group-kp365-member-sibling",
            parent="group-kp365-member",
            parent_space_id=root,
            tailnet_id=root,
        )

        sidecar = FakeMembershipSidecar(owner=ALICE_OWNER)
        bob1 = member("bob", "bob-dev-1")
        bob1_peer = key("bob-dev-1-peer")
        bob1["clientPublicByServer"][sidecar.local["serverPublic"]] = bob1_peer
        bob2 = member("bob", "bob-dev-2")
        bob2_peer = key("bob-dev-2-peer")
        bob2["clientPublicByServer"][sidecar.local["serverPublic"]] = bob2_peer
        sidecar.seed(root, members=[sidecar.local, bob1])

        _record_issuance(
            app,
            root=root,
            space_id=root,
            invite_id="inv-01-bob1-root",
            generation="gen-bob1-root",
            sub=BOB_UID,
            owner="bob",
            peer=bob1_peer,
        )
        _record_issuance(
            app,
            root=root,
            space_id=child,
            invite_id="inv-02-bob1-child",
            generation="gen-bob1-child",
            sub=BOB_UID,
            owner="bob",
            peer=bob1_peer,
        )
        decisions = [
            _decision(
                root=root,
                space_id=root,
                invite_id="inv-01-bob1-root",
                generation="gen-bob1-root",
                owner="bob",
                device=bob1,
                peer=bob1_peer,
                bound_subject=BOB_UID,
            ),
            _decision(
                root=root,
                space_id=child,
                invite_id="inv-02-bob1-child",
                generation="gen-bob1-child",
                owner="bob",
                device=bob1,
                peer=bob1_peer,
                bound_subject=BOB_UID,
            ),
        ]
        withdrawn: list[dict[str, Any]] = []
        _wire_sidecar(app, sidecar, decisions, withdrawn)

        reconcile_invitations(app)
        assert _active_modes(fs, root)["user:bob"] == "rw"
        assert _active_modes(fs, root_acl)["user:bob"] == "ro"
        assert _active_modes(fs, child)["user:bob"] == "rw"
        assert _active_modes(fs, child_acl)["user:bob"] == "ro"
        assert "user:bob" not in _active_modes(fs, sibling)

        before_root_row = _row(fs, root, "user:bob")
        before_root_acl_row = _row(fs, root_acl, "user:bob")
        before_child_row = _row(fs, child, "user:bob")
        before_child_acl_row = _row(fs, child_acl, "user:bob")

        assert (
            precheck_org_member_admission(
                app, tailnet_id=root, space_id=root, owner="bob", verified_sub=BOB_UID
            )
            == ""
        )
        assert (
            precheck_org_member_admission(
                app, tailnet_id=root, space_id=child, owner="bob", verified_sub=BOB_UID
            )
            == ""
        )

        sidecar.tailnets[root]["members"]["bob-dev-2"] = deepcopy(bob2)
        _record_issuance(
            app,
            root=root,
            space_id=root,
            invite_id="inv-03-bob2-root",
            generation="gen-bob2-root",
            acl=root_acl,
            sub=BOB_UID,
            owner="bob",
            peer=bob2_peer,
        )
        _record_issuance(
            app,
            root=root,
            space_id=child,
            invite_id="inv-04-bob2-child",
            generation="gen-bob2-child",
            acl=child_acl,
            sub=BOB_UID,
            owner="bob",
            peer=bob2_peer,
        )
        decisions.extend(
            [
                _decision(
                    root=root,
                    space_id=root,
                    invite_id="inv-03-bob2-root",
                    generation="gen-bob2-root",
                    owner="bob",
                    device=bob2,
                    peer=bob2_peer,
                    bound_subject=BOB_UID,
                ),
                _decision(
                    root=root,
                    space_id=child,
                    invite_id="inv-04-bob2-child",
                    generation="gen-bob2-child",
                    owner="bob",
                    device=bob2,
                    peer=bob2_peer,
                    bound_subject=BOB_UID,
                ),
            ]
        )

        reconcile_invitations(app)
        reconcile_invitations(app)

        assert withdrawn == []
        assert sidecar.tailnets[root]["members"]["bob-dev-2"]["state"] == "active"
        assert _row(fs, root, "user:bob") == before_root_row
        assert _row(fs, root_acl, "user:bob") == before_root_acl_row
        assert _row(fs, child, "user:bob") == before_child_row
        assert _row(fs, child_acl, "user:bob") == before_child_acl_row
        assert "user:bob" not in _active_modes(fs, sibling)
        assert "user:bob" not in _active_modes(fs, sibling_acl)

        decisions[2]["state"] = "withdrawn"
        reconcile_invitations(app)
        assert _row(fs, root, "user:bob") == before_root_row
        assert _row(fs, root_acl, "user:bob") == before_root_acl_row
        assert sidecar.tailnets[root]["members"]["bob-dev-1"]["state"] == "active"

        for sid, mode in ((child, "rw"), (child_acl, "ro")):
            fs.remove_member(sid, "user:bob")
            fs.invite(sid, "user:bob", mode)
        replacement = (_row(fs, child, "user:bob"), _row(fs, child_acl, "user:bob"))
        assert replacement[0].added_at != before_child_row.added_at
        assert replacement[1].added_at != before_child_acl_row.added_at
        reconcile_invitations(app)
        reconcile_invitations(app)
        assert decisions[3]["state"] == "withdrawn"
        assert (_row(fs, child, "user:bob"), _row(fs, child_acl, "user:bob")) == replacement
        assert sidecar.tailnets[root]["members"]["bob-dev-1"]["state"] == "active"
    finally:
        _close_app(app)


def test_same_account_security_controls_reject_unbound_wrong_uid_and_unproven_seats(
    tmp_path: Path,
) -> None:
    """Unbound invites, different UIDs, unproven manual seats, and non-root child joins stay rejected."""
    app = _make_app(tmp_path, store_dir=tmp_path / "orgfs-store")
    try:
        fs = app._orgfs_runtime.facade
        root, root_acl = _create_bound_org(app, "group-kp365-ctrl")
        child, _child_acl = _create_bound_org(
            app,
            "group-kp365-ctrl-child",
            parent="group-kp365-ctrl",
            parent_space_id=root,
            tailnet_id=root,
        )

        fs.invite(root, "user:manual", "rw")
        fs.invite(root_acl, "user:manual", "ro")

        assert (
            precheck_org_member_admission(
                app, tailnet_id=root, space_id=root, owner=ALICE_OWNER, verified_sub=CAROL_UID
            )
            == "MEMBER_CONFLICT"
        )
        assert (
            precheck_org_member_admission(
                app, tailnet_id=root, space_id=root, owner="manual", verified_sub=CAROL_UID
            )
            == "MEMBER_CONFLICT"
        )
        assert (
            precheck_org_member_admission(
                app, tailnet_id=root, space_id=child, owner="carol", verified_sub=CAROL_UID
            )
            == "ORG_ACTION_NOT_AUTHORIZED"
        )

        assert (
            admit_org_member(
                app,
                tailnet_id=root,
                space_id=root,
                invite_id="inv-unbound-owner",
                generation="gen-unbound-owner",
                owner=ALICE_OWNER,
                bound_subject="",
                device_id="alice-unbound-dev",
                peer=key("alice-unbound-peer"),
            )
            == "NO_WRITE_MEMBER_CONFLICT"
        )
        assert (
            admit_org_member(
                app,
                tailnet_id=root,
                space_id=root,
                invite_id="inv-wrong-uid-owner",
                generation="gen-wrong-uid-owner",
                owner=ALICE_OWNER,
                bound_subject=CAROL_UID,
                device_id="alice-spoof-dev",
                peer=key("alice-spoof-peer"),
            )
            == "NO_WRITE_MEMBER_CONFLICT"
        )
        assert (
            admit_org_member(
                app,
                tailnet_id=root,
                space_id=root,
                invite_id="inv-unproven-manual",
                generation="gen-unproven-manual",
                owner="manual",
                bound_subject=CAROL_UID,
                device_id="manual-dev-2",
                peer=key("manual-dev-2-peer"),
            )
            == "NO_WRITE_MEMBER_CONFLICT"
        )

        sidecar = FakeMembershipSidecar(owner=ALICE_OWNER)
        bob1 = member("bob", "bob-dev-1")
        bob1_peer = key("bob-ctrl-1-peer")
        bob1["clientPublicByServer"][sidecar.local["serverPublic"]] = bob1_peer
        sidecar.seed(root, members=[sidecar.local, bob1])
        _record_issuance(
            app,
            root=root,
            space_id=root,
            invite_id="inv-bob-seed",
            generation="gen-bob-seed",
            sub=BOB_UID,
            owner="bob",
            peer=bob1_peer,
        )
        decisions = [
            _decision(
                root=root,
                space_id=root,
                invite_id="inv-bob-seed",
                generation="gen-bob-seed",
                owner="bob",
                device=bob1,
                peer=bob1_peer,
                bound_subject=BOB_UID,
            )
        ]
        withdrawn: list[dict[str, Any]] = []
        _wire_sidecar(app, sidecar, decisions, withdrawn)
        reconcile_invitations(app)
        assert _active_modes(fs, root)["user:bob"] == "rw"

        assert (
            precheck_org_member_admission(
                app, tailnet_id=root, space_id=root, owner="bob", verified_sub=CAROL_UID
            )
            == "MEMBER_CONFLICT"
        )
        assert (
            admit_org_member(
                app,
                tailnet_id=root,
                space_id=root,
                invite_id="inv-bob-unbound",
                generation="gen-bob-unbound",
                owner="bob",
                bound_subject="",
                device_id="bob-dev-2",
                peer=key("bob-ctrl-2-peer"),
            )
            == "NO_WRITE_MEMBER_CONFLICT"
        )
        assert (
            admit_org_member(
                app,
                tailnet_id=root,
                space_id=root,
                invite_id="inv-bob-wrong-uid",
                generation="gen-bob-wrong-uid",
                owner="bob",
                bound_subject=CAROL_UID,
                device_id="bob-dev-2",
                peer=key("bob-ctrl-2-peer"),
            )
            == "NO_WRITE_MEMBER_CONFLICT"
        )
    finally:
        _close_app(app)


@pytest.mark.parametrize("scope", ["root", "child"])
@pytest.mark.parametrize("ordering", ["redeem-first", "withdraw-first", "deadline", "lost-create"])
def test_seat_removal_orders_against_attachment(tmp_path: Path, scope: str, ordering: str) -> None:
    app = _make_app(tmp_path)
    try:
        fs = app._orgfs_runtime.facade
        root_org = "group-kp365-order"
        root, root_acl = _create_bound_org(app, root_org)
        org, directory, acl = root_org, root, root_acl
        if scope == "child":
            org = root_org + "-child"
            directory, acl = _create_bound_org(
                app, org, parent=root_org, parent_space_id=root, tailnet_id=root,
            )
        sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id=app.node_id)
        first, second, unrelated = member("bob", "bob-first"), member("bob", "bob-second"), member("carol", "carol-first")
        peer = key("bob-second-peer")
        second["clientPublicByServer"][sidecar.local["serverPublic"]] = peer
        devices = [sidecar.local, first, unrelated]
        if scope == "child":
            devices.append(second)
        sidecar.seed(root, members=devices)
        table = sidecar.tailnets[root]
        for sid, mode in ((root, "rw"), (root_acl, "ro"), (directory, "rw"), (acl, "ro")):
            if "user:bob" not in _active_modes(fs, sid):
                fs.invite(sid, "user:bob", mode)
        _record_issuance(
            app, root=root, space_id=directory, invite_id="attachment", generation="grant-bob-second",
            sub=BOB_UID, owner="bob", peer=peer, acl=acl, uncertain=ordering == "lost-create",
        )
        consumer = _decision(
            root=root, space_id=directory, invite_id="attachment", generation="grant-bob-second",
            owner="bob", device=second, peer=peer,
        )
        identity = ("owner", "deviceId", "peer", "masterPublic", "serverPublic")
        decision = {**consumer, **dict.fromkeys(identity, ""), "state": "issued"}
        lock = threading.Lock()
        started = threading.Event()
        attempted = threading.Event()
        withdrawal_ids = []
        original = sidecar.membership_request

        def request(op, params, *, deadline):
            if op == "invite-decisions":
                return {"decisions": [{**decision, "boundSubject": BOB_UID}], "next": ""}
            if op == "invite-create" and ordering == "lost-create":
                assert params == {
                    "operationId": "grant-bob-second", "tailnetId": root, "spaceId": directory,
                    "boundOwner": "bob", "boundSubject": BOB_UID, "boundClientPublic": peer,
                    "expiresAtMs": 1797220800000, "existingMember": True,
                }
                return {"invite": {
                    "version": 3, "tailnetId": root, "authority": table["authority"],
                    "inviteId": "attachment", "token": "t" * 32, "expiresAtMs": params["expiresAtMs"],
                }}
            if op != "invite-withdraw":
                return original(op, params, timeout=deadline)
            withdrawal_ids.append(params["operationId"])
            started.set()
            if ordering != "withdraw-first":
                assert attempted.wait(3)
            if ordering == "deadline" and len(withdrawal_ids) == 1:
                raise ForwardingSidecarError("deadline", code="MEMBERSHIP_SIDECAR_TIMEOUT")
            with lock:
                decision["state"] = "withdrawn"
                return {**decision, "withdrawn": True, "consumed": bool(decision["deviceId"])}

        def redeem():
            with lock:
                if decision["state"] != "issued":
                    return False
                decision.update(consumer)
                if scope == "root":
                    table["revision"] += 1
                    table["members"][second["deviceId"]] = deepcopy(second)
                return True

        app.network_isolated = False
        app._forwarding_supervisor = sidecar
        app._tailnet_service._rpc.request = request
        args = {"org": org, "user": "bob"}
        preview = ipc_org_remove(app, args)
        confirm = {**args, "confirmed": True, "operationId": preview["operationId"], "deviceIds": preview["deviceIds"]}
        if ordering == "withdraw-first":
            assert ipc_org_remove(app, confirm)["phase"] == "complete"
            assert redeem() is False
        else:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(ipc_org_remove, app, confirm)
                assert started.wait(3)
                assert "user:bob" in _active_modes(fs, directory)
                assert redeem() is True
                attempted.set()
                if ordering == "deadline":
                    with pytest.raises(DaemonRequestError) as failure:
                        pending.result(timeout=3)
                    assert failure.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
                    assert "user:bob" in _active_modes(fs, directory)
                    assert "user:bob" in _active_modes(fs, acl)
                    assert ipc_org_remove(app, confirm)["phase"] == "complete"
                    assert len(withdrawal_ids) == 2 and len(set(withdrawal_ids)) == 1
                else:
                    assert pending.result(timeout=3)["phase"] == "complete"
        assert decision["state"] == "withdrawn"
        reconcile_invitations(app)
        assert "user:bob" not in _active_modes(fs, directory)
        assert "user:bob" not in _active_modes(fs, acl)
        assert table["members"][unrelated["deviceId"]]["state"] == "active"
        if scope == "child":
            assert table["members"][first["deviceId"]]["state"] == "active"
            assert table["members"][second["deviceId"]]["state"] == "active"
            assert "user:bob" in _active_modes(fs, root)
        elif ordering != "withdraw-first":
            assert table["members"][second["deviceId"]]["state"] == "tombstone"
    finally:
        _close_app(app)


@pytest.mark.parametrize("scope", ["root", "child"])
def test_mailbox_issuer_journals_verified_owner_seat_before_sidecar(tmp_path: Path, scope: str) -> None:
    app = _make_app(tmp_path)
    try:
        root_org = "group-kp365-issue"
        root, root_acl = _create_bound_org(app, root_org)
        org, directory, acl = root_org, root, root_acl
        if scope == "child":
            org = root_org + "-child"
            directory, acl = _create_bound_org(
                app, org, parent=root_org, parent_space_id=root, tailnet_id=root,
            )
        fs = app._orgfs_runtime.facade
        before = [fs.read_space_members(sid) for sid in (directory, acl)]
        sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id=app.node_id, now_ms=None)
        sidecar.optional_fields = {
            **sidecar.optional_fields,
            "invite-create": {"boundOwner", "boundSubject", "boundClientPublic", "existingMember"},
        }
        sidecar.seed(root)
        app.network_isolated = False
        app._forwarding_supervisor = sidecar
        sealed = []
        app._sidecar_mailbox = SimpleNamespace(
            mailbox_seal=lambda **fields: sealed.append(fields) or {"ciphertext": "sealed-ciphertext"},
        )
        admission = OrgRequestAdmission(app, lambda *args: None, None)
        issue = admission.authority_ports.issuer.issue_and_encrypt
        peer = key("attachment-owner")
        fields = {
            "operation_id": "owner-kp365-attachment", "org": org, "space_id": directory, "tailnet_id": root,
            "mailbox_id": "test-mailbox", "verified_sub": ALICE_UID, "preferred_username": ALICE_OWNER,
            "device_public_key": peer, "request_id": "request-owner-second",
        }
        attempts = []

        def request(op, params, *, deadline):
            if op != "invite-create":
                return sidecar.membership_request(op, params, timeout=deadline)
            saved = read_issuance_state(app.mobe_home, directory, fields["operation_id"])
            assert saved["seatVersion"]["spaceId"] == directory
            assert saved["seatVersion"]["aclSpaceId"] == acl
            assert saved["seatVersion"]["sub"] == ALICE_UID
            assert saved["devicePublicKey"] == peer
            assert params["existingMember"] is True
            attempts.append(dict(params))
            result = sidecar.membership_request(op, params, timeout=deadline)
            if len(attempts) == 1:
                assert saved["storedInviteId"] is None and saved["inviteStored"] is False
                raise ForwardingSidecarError("deadline", code="MEMBERSHIP_SIDECAR_TIMEOUT")
            return result

        app._tailnet_service._rpc.request = request
        with pytest.raises(OrgNetworkError) as wrong_subject:
            issue(**{**fields, "verified_sub": CAROL_UID})
        assert wrong_subject.value.code == "MEMBER_CONFLICT"
        with pytest.raises(OrgNetworkError) as timeout:
            issue(**fields)
        assert timeout.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
        assert not sealed
        with pytest.raises(OrgNetworkError) as wrong_peer:
            issue(**{**fields, "device_public_key": key("another-attachment")})
        assert wrong_peer.value.code == "OPERATION_CONFLICT"
        issue(**fields)
        saved = read_issuance_state(app.mobe_home, directory, fields["operation_id"])
        assert saved["inviteStored"] is True
        assert list(sidecar.tailnets[root]["invites"]) == [saved["storedInviteId"]]
        assert attempts[0] == attempts[1]
        assert len(sealed) == 1
        write_issuance_state(app.mobe_home, {**saved, "seatWithdrawal": "pending"})
        with pytest.raises(OrgNetworkError) as withdrawn:
            issue(**fields)
        assert withdrawn.value.code == "OPERATION_CONFLICT"
        assert len(attempts) == 2 and len(sealed) == 1
        assert [fs.read_space_members(sid) for sid in (directory, acl)] == before
    finally:
        _close_app(app)


def test_child_delete_fences_issued_owner_attachment(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        root_org = "group-kp365-delete"
        root, _ = _create_bound_org(app, root_org)
        org = root_org + "-child"
        child, acl = _create_bound_org(app, org, parent=root_org, parent_space_id=root, tailnet_id=root)
        _record_issuance(
            app, root=root, space_id=child, acl=acl, invite_id="unspent", generation="child-owner",
            sub=ALICE_UID, owner=ALICE_OWNER, peer=key("owner-deleting-child"),
        )
        sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id=app.node_id)
        sidecar.seed(root, members=[sidecar.local, member("carol", "unrelated-root-device")])
        app.network_isolated = False
        app._forwarding_supervisor = sidecar
        calls = []

        def request(op, params, *, deadline):
            if op != "invite-withdraw":
                return sidecar.membership_request(op, params, timeout=deadline)
            calls.append(params)
            if len(calls) == 1:
                raise ForwardingSidecarError("deadline", code="MEMBERSHIP_SIDECAR_TIMEOUT")
            return {
                "tailnetId": root, "spaceId": child, "inviteId": "unspent", "generation": "child-owner",
                "state": "withdrawn", "owner": "", "deviceId": "", "peer": "", "masterPublic": "",
                "serverPublic": "", "withdrawn": True, "consumed": False,
            }

        app._tailnet_service._rpc.request = request
        preview = ipc_org_delete(app, {"org": org})
        confirm = {"org": org, "confirmed": True, "operationId": preview["operationId"]}
        with pytest.raises(DaemonRequestError) as timeout:
            ipc_org_delete(app, confirm)
        assert timeout.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
        assert ipc_org_delete(app, confirm)["phase"] == "complete"
        assert len(calls) == 2 and calls[0] == calls[1]
        assert sidecar.tailnets[root]["members"]["unrelated-root-device"]["state"] == "active"
    finally:
        _close_app(app)


@pytest.mark.parametrize("mutation", ["remove", "delete"])
def test_org_actor_responds_while_seat_issuance_holds_fence(tmp_path, monkeypatch, mutation):
    app = _make_app(tmp_path)
    in_issuance = threading.Event()
    waiting_for_fence = threading.Event()
    finish_issuance = threading.Event()
    in_withdrawal = threading.Event()
    finish_withdrawal = threading.Event()
    mailbox_lock = mailbox_store.mailbox_space_lock

    @contextmanager
    def observe_lock(home, space_id, **kwargs):
        waiting_for_fence.set()
        with mailbox_lock(home, space_id, **kwargs):
            yield

    try:
        root_org = "group-kp365-contention"
        root, _ = _create_bound_org(app, root_org)
        org = root_org + "-child"
        child, acl = _create_bound_org(app, org, parent=root_org, parent_space_id=root, tailnet_id=root)
        fs = app._orgfs_runtime.facade
        fs.invite(child, "user:bob", "rw")
        fs.invite(acl, "user:bob", "ro")
        sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id=app.node_id, now_ms=None)
        sidecar.optional_fields = {
            **sidecar.optional_fields,
            "invite-create": {"boundOwner", "boundSubject", "boundClientPublic", "existingMember"},
        }
        sidecar.seed(root, members=[sidecar.local, member("carol", "unrelated-root-device")])
        app.network_isolated = False
        app._forwarding_supervisor = sidecar
        app._sidecar_mailbox = SimpleNamespace(mailbox_seal=lambda **_: {"ciphertext": "sealed-ciphertext"})
        issue = OrgRequestAdmission(app, lambda *args: None, None).authority_ports.issuer.issue_and_encrypt
        fields = {
            "operation_id": "contending-owner-issuance", "org": org, "space_id": child, "tailnet_id": root,
            "mailbox_id": "test-mailbox", "verified_sub": ALICE_UID, "preferred_username": ALICE_OWNER,
            "device_public_key": key("contending-owner-device"), "request_id": "contending-owner-request",
        }
        calls = []
        issued = []

        def request(op, params, *, deadline):
            if op == "invite-create":
                in_issuance.set()
                assert finish_issuance.wait(10)
                result = sidecar.membership_request(op, params, timeout=deadline)
                issued.append(result["invite"]["inviteId"])
                return result
            if op == "invite-withdraw":
                calls.append(params)
                assert (params["inviteId"], params["generation"]) == (
                    (issued[0], fields["operation_id"]) if mutation == "delete" else ("bob-attachment", "bob-grant")
                )
                if len(calls) == 1:
                    in_withdrawal.set()
                    assert finish_withdrawal.wait(10)
                    raise ForwardingSidecarError("deadline", code="MEMBERSHIP_SIDECAR_TIMEOUT")
                return {
                    "tailnetId": root, "spaceId": child, "inviteId": params["inviteId"],
                    "generation": params["generation"], "state": "withdrawn", "owner": "",
                    "deviceId": "", "peer": "", "masterPublic": "", "serverPublic": "",
                    "withdrawn": True, "consumed": False,
                }
            return sidecar.membership_request(op, params, timeout=deadline)

        app._tailnet_service._rpc.request = request
        mutate, args = ipc_org_delete, {"org": org}
        if mutation == "remove":
            _record_issuance(
                app, root=root, space_id=child, acl=acl, invite_id="bob-attachment", generation="bob-grant",
                sub=BOB_UID, owner="bob", peer=key("bob-contending-device"),
            )
            mutate, args = ipc_org_remove, {"org": org, "user": "bob"}
        preview = mutate(app, args)
        confirm = {**args, "confirmed": True, "operationId": preview["operationId"]}
        if mutation == "remove":
            confirm["deviceIds"] = preview["deviceIds"]
        actor = _org_actors(app).for_org(org)
        monkeypatch.setattr(mailbox_store, "mailbox_space_lock", observe_lock)
        with ThreadPoolExecutor(max_workers=3) as pool:
            issuance = pool.submit(issue, **fields)
            try:
                assert in_issuance.wait(5)
                pending = pool.submit(mutate, app, confirm)
                assert waiting_for_fence.wait(5)
                assert pool.submit(actor.roster).result(timeout=2).writable
                assert not pending.done()
                assert not calls
                assert "user:bob" in _active_modes(fs, child)
            finally:
                finish_issuance.set()
            try:
                issuance.result(timeout=5)
                assert in_withdrawal.wait(5)
                assert pool.submit(actor.roster).result(timeout=2).writable
                assert not pending.done()
                assert "user:bob" in _active_modes(fs, child)
            finally:
                finish_withdrawal.set()
            with pytest.raises(DaemonRequestError) as timeout:
                pending.result(timeout=5)
        assert timeout.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
        assert actor.roster().writable
        assert "user:bob" in _active_modes(fs, child)
        assert "user:bob" in _active_modes(fs, acl)
        result = mutate(app, confirm)
        assert result["phase"] == "complete"
        assert result["operationId"] == preview["operationId"]
        assert len(calls) == 2 and calls[0] == calls[1]
        if mutation == "remove":
            assert "user:bob" not in _active_modes(fs, child)
            assert "user:bob" not in _active_modes(fs, acl)
        else:
            assert actor.snapshot().retired
        assert sidecar.tailnets[root]["members"]["unrelated-root-device"]["state"] == "active"
    finally:
        _close_app(app)
