# Decision record (Personal Tailnet P0 item 3, 2026-12-13):
# - Proves the current organization authority rejects admission based only on
#   a proposed personal guarantor/endorsement record, using existing invite
#   and reconciliation fixture semantics from tests/daemon/org/cell_actor/
#   member_admit/.
# - Asserts the active admission contract (closed OrgDirectory device schema,
#   quarantine as invalid-device-record, no OrgFS seat write, no Tailcat
#   member-announce or roster mutation) as ordinary passing assertions.
# - Marks the unfinished future P6 authority-sweep story (authored, endorsed
#   device row with no invite, signer tied to already-confirmed m1 via device
#   UID, candidate row and DeviceEvent identifying the same candidate) with
#   xfail(strict=False, reason='pending: ...'). The endorsement envelope below
#   is explicitly test-only pending the P2/P6 codec and defines no public
#   wire contract or validity assumptions beyond §8.7.
"""Personal Tailnet P0: guarantor-only org admission refusal and future P6 xfail."""

from __future__ import annotations

import base64
from copy import deepcopy
from datetime import UTC, datetime
import json
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from mobe.core.app.application.netendpoints.org_admission import admit_org_member
from mobe.core.app.application.netendpoints.reconciliation import reconcile_invitations
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.request.store import write_issuance_state
from mobe.core.domain.cells.kinds.user.impl.devices import DeviceEvent
from mobe.core.domain.cells.kinds.user.user_key.crypto import canonical_bytes, decode
from mobe.core.domain.cells.ports import CellIdentity
from mobe.identity import (
    DirectoryDevice,
    UserKey,
    directory_device_path,
    protected_directory_author_allowed,
)
from tests.daemon.org.cell_actor.member_admit.test_member_admit_callback import (
    ALICE_OWNER,
    BOB_UID,
    CAROL_UID,
    _active_modes,
    _close_app,
    _create_bound_org,
    _make_app,
    _row,
)
from tests.support.tailnet_membership import FakeMembershipSidecar, key, member

TEST_ISSUER = "https://issuer.p0.test"
TEST_ONLY_ENDORSEMENT_DOMAIN = b"mobe/personal-tailnet/test-only-endorsement/v1\x00"


def _make_user_key(
    state_dir: Path,
    *,
    owner: str,
    subject: str,
    device_uid: str,
    fingerprint: str,
) -> tuple[str, str, str]:
    store = UserKey.Store(
        state_dir=state_dir,
        owner=owner,
        subject=subject,
        device_uid=device_uid,
        fingerprint=fingerprint,
    )
    store.ensure()
    record = store.load_for_signing()
    assert record.private_key is not None
    return record.key_id, record.public_key, record.private_key


def _sign_test_only_endorsement(
    *,
    guarantor_device_uid: str,
    guarantor_keys: tuple[str, str, str],
    candidate_device_uid: str,
    candidate_generation: int,
    candidate_key_id: str,
    candidate_public_key: str,
    candidate_master_public: str,
) -> dict[str, object]:
    """Build a test-only signed endorsement envelope pending the P2/P6 codec."""

    guarantor_key_id, guarantor_public_key, guarantor_private_key = guarantor_keys
    payload: dict[str, object] = {
        "envelopeKind": "test-only-pending-p2-p6-codec",
        "guarantorDevice": f"d.{guarantor_device_uid}",
        "guarantorDeviceUid": guarantor_device_uid,
        "guarantorKeyId": guarantor_key_id,
        "guarantorPublicKey": guarantor_public_key,
        "targetDevice": f"d.{candidate_device_uid}",
        "targetDeviceUid": candidate_device_uid,
        "targetGeneration": candidate_generation,
        "targetKeyId": candidate_key_id,
        "targetPublicKey": candidate_public_key,
        "targetMasterPublic": candidate_master_public,
    }
    signer = Ed25519PrivateKey.from_private_bytes(decode(guarantor_private_key, 32))
    signature = base64.b64encode(
        signer.sign(TEST_ONLY_ENDORSEMENT_DOMAIN + canonical_bytes(payload))
    ).decode("ascii")
    return {**payload, "signature": signature}


def _setup_authority_with_admitted_bob(
    tmp_path: Path, org: str
) -> tuple[
    object,
    object,
    str,
    str,
    FakeMembershipSidecar,
    list[dict[str, object]],
    dict[str, object],
    str,
]:
    app = _make_app(tmp_path, store_dir=tmp_path / "orgfs-store")
    fs = app._orgfs_runtime.facade
    root, acl = _create_bound_org(app, org)
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER)
    app._forwarding_supervisor = sidecar

    bob_1_uid = uuid4().hex
    bob_1_device_id = f"d.{bob_1_uid}"
    bob_1 = member("bob", bob_1_device_id)
    bob_1["clientPublicByServer"][sidecar.local["serverPublic"]] = key("bob-g-peer-1")
    sidecar.seed(root, members=[sidecar.local, bob_1])

    first_decision = {
        "inviteId": "inv-g-bob-1",
        "generation": "gen-g-bob-1",
        "tailnetId": root,
        "spaceId": root,
        "state": "redeemed",
        "owner": "bob",
        "boundSubject": BOB_UID,
        "deviceId": bob_1_device_id,
        "peer": key("bob-g-peer-1"),
        "masterPublic": bob_1["masterPublic"],
        "serverPublic": bob_1["serverPublic"],
    }
    write_issuance_state(
        app.mobe_home,
        {
            "spaceId": root,
            "tailnetId": root,
            "storedInviteId": "inv-g-bob-1",
            "operationId": "gen-g-bob-1",
            "sub": BOB_UID,
            "preferredUsername": "bob",
            "devicePublicKey": key("bob-g-peer-1"),
            "inviteStored": True,
            "token": "fixture-g-1",
            "tokenDigest": "fixture-g-1",
            "expiresAtMs": 1,
        },
    )
    decisions: list[dict[str, object]] = [dict(first_decision)]
    original_request = sidecar.membership_request

    def request(op, params, *, timeout=None):
        if op == "invite-decisions":
            return {"decisions": [dict(item) for item in decisions], "next": ""}
        return original_request(op, params, timeout=timeout)

    sidecar.membership_request = request
    app._tailnet_service._rpc.request = lambda op, params, *, deadline: (
        sidecar.membership_request(op, params, timeout=deadline)
    )
    reconcile_invitations(app)
    assert _active_modes(fs, root)["user:bob"] == "rw"
    assert _active_modes(fs, acl)["user:bob"] == "ro"

    store = OrgFsDirectoryStore(fs)
    store.ensure_org_directory_roots(org)
    confirmed_m1 = DirectoryDevice(
        device_id=bob_1_device_id,
        owner="bob",
        server_public=str(bob_1["serverPublic"]),
        client_public=str(bob_1["masterPublic"]),
        address=str(bob_1["address"]),
        key_generation=1,
        updated_at=datetime.now(UTC).isoformat(),
        device_uid=bob_1_uid,
    )
    previous_author = fs.author
    fs.author = "user:bob"
    try:
        store.put_device(org, confirmed_m1)
    finally:
        fs.author = previous_author
    listed_m1 = [
        dev for dev in store.list_devices(org) if dev.device_id == bob_1_device_id
    ]
    assert len(listed_m1) == 1 and listed_m1[0].device_uid == bob_1_uid
    return app, fs, root, acl, sidecar, decisions, bob_1, bob_1_uid


def _build_proposed_guarantor_device_row(
    tmp_path: Path,
    *,
    owner: str,
    subject: str,
    guarantor_device_uid: str,
    candidate_device_uid: str,
    candidate_master_public: str,
    candidate_server_public: str,
) -> dict[str, object]:
    """Build a test-only proposed org directory row carrying DeviceEvent + endorsement."""

    candidate_device_id = f"d.{candidate_device_uid}"
    guarantor_keys = _make_user_key(
        tmp_path / "guarantor-state",
        owner=owner,
        subject=subject,
        device_uid=guarantor_device_uid,
        fingerprint="a" * 64,
    )
    candidate_keys = _make_user_key(
        tmp_path / "candidate-state",
        owner=owner,
        subject=subject,
        device_uid=candidate_device_uid,
        fingerprint="b" * 64,
    )
    cell_identity = CellIdentity(
        authority=f"user:{subject}",
        writer=f"user:{owner}",
        issuer=TEST_ISSUER,
        home_bound=True,
    )
    device_event = DeviceEvent.sign(
        cell_identity,
        candidate_device_id,
        1,
        "active",
        *candidate_keys,
    )
    assert DeviceEvent.read(cell_identity, device_event.wire()) == device_event
    endorsement = _sign_test_only_endorsement(
        guarantor_device_uid=guarantor_device_uid,
        guarantor_keys=guarantor_keys,
        candidate_device_uid=candidate_device_uid,
        candidate_generation=1,
        candidate_key_id=candidate_keys[0],
        candidate_public_key=candidate_keys[1],
        candidate_master_public=candidate_master_public,
    )
    base = DirectoryDevice(
        device_id=candidate_device_id,
        owner=owner,
        server_public=candidate_server_public,
        client_public=candidate_master_public,
        address="tc-proposed-guarantor-address",
        key_generation=1,
        updated_at=datetime.now(UTC).isoformat(),
        device_uid=candidate_device_uid,
    ).as_record()
    row = {
        **base,
        "deviceEvent": device_event.wire(),
        "endorsement": endorsement,
    }
    assert row["deviceId"] == candidate_device_id == device_event.device == endorsement["targetDevice"]
    assert row["deviceUid"] == candidate_device_uid == endorsement["targetDeviceUid"]
    assert endorsement["guarantorDevice"] == f"d.{guarantor_device_uid}"
    return row


def test_directory_model_and_store_reject_proposed_guarantor_row_with_no_admission(
    tmp_path: Path,
) -> None:
    """Proposed guarantor fields in an org directory row fail closed with zero seat or roster writes."""

    org = "group-guarantor-reject"
    app, fs, root, acl, sidecar, _decisions, _bob_1, bob_1_uid = (
        _setup_authority_with_admitted_bob(tmp_path, org)
    )
    try:
        bob_2_uid = uuid4().hex
        bob_2_device_id = f"d.{bob_2_uid}"
        bob_2_master = key("bob-g-master-2")
        bob_2_server = key("bob-g-server-2")
        proposed_row = _build_proposed_guarantor_device_row(
            tmp_path,
            owner="bob",
            subject=BOB_UID,
            guarantor_device_uid=bob_1_uid,
            candidate_device_uid=bob_2_uid,
            candidate_master_public=bob_2_master,
            candidate_server_public=bob_2_server,
        )

        with pytest.raises(ValueError, match="unknown keys"):
            DirectoryDevice.from_record(proposed_row)

        before_dir_modes = _active_modes(fs, root)
        before_acl_modes = _active_modes(fs, acl)
        before_bob_dir = _row(fs, root, "user:bob")
        before_bob_acl = _row(fs, acl, "user:bob")
        before_tailnet = deepcopy(sidecar.tailnets[root])
        before_calls = list(sidecar.calls)

        store = OrgFsDirectoryStore(fs)
        path = directory_device_path("bob", bob_2_device_id)
        previous_author = fs.author
        fs.author = "user:bob"
        try:
            fs.write_text(
                root,
                path,
                json.dumps(proposed_row, sort_keys=True, separators=(",", ":")),
            )
        finally:
            fs.author = previous_author

        devices, status = store.scan_devices(org)
        assert all(dev.device_id != bob_2_device_id for dev in devices)
        problems = status.get("dataProblems") or []
        assert any(
            problem.get("path") == path
            and problem.get("reason") == "invalid-device-record"
            and problem.get("deviceId") == bob_2_device_id
            for problem in problems
        )

        reconcile_invitations(app)
        assert _active_modes(fs, root) == before_dir_modes
        assert _active_modes(fs, acl) == before_acl_modes
        assert _row(fs, root, "user:bob") == before_bob_dir
        assert _row(fs, acl, "user:bob") == before_bob_acl
        assert sidecar.tailnets[root] == before_tailnet
        assert bob_2_device_id not in sidecar.tailnets[root]["members"]
        new_ops = [op for op, _params in sidecar.calls[len(before_calls):]]
        assert "member-announce" not in new_ops
    finally:
        _close_app(app)


def test_authority_reconciliation_rejects_guarantor_only_candidate_without_invite_or_roster(
    tmp_path: Path,
) -> None:
    """Reconciliation enforces the active invite+roster contract and ignores guarantor-only candidates."""

    org = "group-guarantor-reconcile"
    app, fs, root, acl, sidecar, decisions, _bob_1, _bob_1_uid = (
        _setup_authority_with_admitted_bob(tmp_path, org)
    )
    try:
        carol_1_uid = uuid4().hex
        carol_2_uid = uuid4().hex
        carol_2_device_id = f"d.{carol_2_uid}"
        carol_master = key("carol-g-master")
        carol_server = key("carol-g-server")
        carol_peer = key("carol-g-peer")
        proposed_row = _build_proposed_guarantor_device_row(
            tmp_path,
            owner="carol",
            subject=CAROL_UID,
            guarantor_device_uid=carol_1_uid,
            candidate_device_uid=carol_2_uid,
            candidate_master_public=carol_master,
            candidate_server_public=carol_server,
        )

        before_dir_modes = _active_modes(fs, root)
        before_acl_modes = _active_modes(fs, acl)
        before_tailnet = deepcopy(sidecar.tailnets[root])
        before_calls = list(sidecar.calls)

        decisions.append(
            {
                "inviteId": "guarantor-only-carol",
                "generation": "guarantor-gen-1",
                "tailnetId": root,
                "spaceId": root,
                "state": "redeemed",
                "owner": "carol",
                "boundSubject": CAROL_UID,
                "deviceId": carol_2_device_id,
                "peer": carol_peer,
                "masterPublic": carol_master,
                "serverPublic": carol_server,
                "endorsement": proposed_row["endorsement"],
            }
        )

        reconcile_invitations(app)
        assert "user:carol" not in _active_modes(fs, root)
        assert "user:carol" not in _active_modes(fs, acl)
        assert _active_modes(fs, root) == before_dir_modes
        assert _active_modes(fs, acl) == before_acl_modes
        assert sidecar.tailnets[root] == before_tailnet
        new_ops = [op for op, _params in sidecar.calls[len(before_calls):]]
        assert "member-announce" not in new_ops

        existing_member_result = admit_org_member(
            app,
            tailnet_id=root,
            space_id=root,
            invite_id="guarantor-only-bob-2",
            generation="guarantor-gen-bob-2",
            owner="bob",
            bound_subject=BOB_UID,
            device_id=f"d.{uuid4().hex}",
            peer=key("bob-g-peer-2"),
        )
        assert existing_member_result == "NO_WRITE_MEMBER_CONFLICT"
        assert sidecar.tailnets[root] == before_tailnet
        assert protected_directory_author_allowed(
            section="user-keys",
            path_principal="user:bob",
            author="user:bob",
            space_owner=f"user:{ALICE_OWNER}",
        ) is False
    finally:
        _close_app(app)


@pytest.mark.xfail(
    strict=False,
    reason="pending: personal-tailnet-p6-org-authority-guarantor-device-admission",
)
def test_authority_accepts_endorsed_second_device_from_guarantor_row_pending_p6(
    tmp_path: Path,
) -> None:
    """Unfinished P6 §8.7 story: authority sweep announces m2 from an authored, m1-endorsed row with no invite.

    Uses a test-only endorsement envelope pending the P2/P6 codec; ties the
    signer to already-confirmed m1 through its device UID and binds the
    candidate row and DeviceEvent to the same candidate device UID.
    """

    org = "group-guarantor-p6"
    app, fs, root, acl, sidecar, _decisions, _bob_1, bob_1_uid = (
        _setup_authority_with_admitted_bob(tmp_path, org)
    )
    try:
        bob_1_device_id = f"d.{bob_1_uid}"
        bob_2_uid = uuid4().hex
        bob_2_device_id = f"d.{bob_2_uid}"
        before_bob_dir = _row(fs, root, "user:bob")
        before_bob_acl = _row(fs, acl, "user:bob")
        before_m1_member = deepcopy(sidecar.tailnets[root]["members"][bob_1_device_id])
        bob_2_master = key("bob-p6-master-2")
        bob_2_server = key("bob-p6-server-2")
        proposed_row = _build_proposed_guarantor_device_row(
            tmp_path,
            owner="bob",
            subject=BOB_UID,
            guarantor_device_uid=bob_1_uid,
            candidate_device_uid=bob_2_uid,
            candidate_master_public=bob_2_master,
            candidate_server_public=bob_2_server,
        )

        path = directory_device_path("bob", bob_2_device_id)
        previous_author = fs.author
        fs.author = "user:bob"
        try:
            fs.write_text(
                root,
                path,
                json.dumps(proposed_row, sort_keys=True, separators=(",", ":")),
            )
        finally:
            fs.author = previous_author

        reconcile_invitations(app)
        members = sidecar.tailnets[root]["members"]
        assert bob_2_device_id in members and members[bob_2_device_id]["state"] == "active"
        assert members[bob_1_device_id] == before_m1_member
        assert _row(fs, root, "user:bob") == before_bob_dir
        assert _row(fs, acl, "user:bob") == before_bob_acl
    finally:
        _close_app(app)
