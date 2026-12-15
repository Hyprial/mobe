# Decision record (Personal Tailnet P0 item 2, 2026-12-13):
# - Reproduces KP-365 MEMBER_CONFLICT through the current approved join flow
#   using the isolated real v8 Tailcat sidecar harness (same synthetic uid,
#   two independently bootstrapped daemon homes) and pins that neither
#   authority membership/roster state nor unexpected joiner local state mutates.
# - Also pins the non-owner existing-member second-device MEMBER_CONFLICT path
#   through the existing authority invite-reconciliation fixture semantics.
# - Keeps KP-365 open until the approved P6 closure conditions in
#   docs/design/org-network-membership-2026-12-11.md §8.7 are met; the
#   separate guarantor-only refusal cases live in
#   test_guarantor_admission_rejection.py.
# - Marks only the real-sidecar test with locked posix_only("AF_UNIX-path"):
#   the reused real-sidecar harness binds unixsock-stream / unix: inbound sockets
#   (_real_sidecar.py:196-203), queries daemon.ps over AF_UNIX
#   (contract/e2e/_runner_shared/ps.py:22, _daemon_runner.py:534-549), waits on
#   fcntl.flock teardown (_daemon_runner.py:743-785), and polls labrelay stdout
#   with select.select (run-tailcat-org-invite-join.py:292). The non-owner
#   reconciliation regression remains unmarked and portable.
"""Personal Tailnet P0: repeatable KP-365 MEMBER_CONFLICT reproduction tests."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from mobe.core.app.application.netendpoints.org_admission import admit_org_member
from mobe.core.app.application.netendpoints.reconciliation import reconcile_invitations
from mobe.core.domain.cells.kinds.org.network.request.store import write_issuance_state
from mobe.core.edge.services.tailnet.receipts import receipt_path
from mobe.kernel import RequestPortError, daemon_request_once
from tests.daemon.org.cell_actor.member_admit.test_member_admit_callback import (
    ALICE_OWNER,
    BOB_UID,
    _active_modes,
    _close_app,
    _create_bound_org,
    _make_app,
    _row,
)
from tests.support.tailnet_membership import FakeMembershipSidecar, key, member

from ._real_sidecar import real_sidecar_pair, resolve_sidecar_binaries


@pytest.fixture(scope="module")
def sidecar_binaries(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
    """Resolve or build the pinned v8 sidecar and labrelay once per module."""

    return resolve_sidecar_binaries(tmp_path_factory.mktemp("p0-kp365-bin"))


def _relative_tree(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(
        str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()
    )


@pytest.mark.posix_only("AF_UNIX-path")
def test_same_uid_second_device_org_join_returns_member_conflict_without_mutation(
    sidecar_binaries: tuple[str, str],
) -> None:
    """KP-365 real-sidecar repro: second device of same uid gets MEMBER_CONFLICT with no mutations."""

    owner = "alice-p0-kp365"
    user_id = "ou_55555555555545558555555555555555"
    name = "KP365"
    with real_sidecar_pair(
        sidecar_binaries,
        owner_a=owner,
        user_id_a=user_id,
        owner_b=owner,
        user_id_b=user_id,
    ) as (node_a, node_b, modules):
        probes = modules["probes"]
        auth = modules["auth"]
        tailcat = modules["tailcat"]

        created = node_a.daemon.command("org", "create", name, "--json")
        assert created.get("ok") is True and created.get("name") == name
        space_id = str(created["spaceId"])
        org = created["org"]
        assert org == f"group-{space_id}"
        acl_space_id = str(created["aclSpaceId"])

        invited = tailcat["_invite_command"](node_a.daemon, "invite", org)
        link = str(invited["link"])
        assert link.startswith("mobe://join#v3.")

        before_dir_members = probes.daemon_request(
            node_a.daemon, "orgfs.members", {"spaceId": space_id}
        )
        before_acl_members = probes.daemon_request(
            node_a.daemon, "orgfs.members", {"spaceId": acl_space_id}
        )
        before_network = probes.daemon_request(
            node_a.daemon, "org.network", {"org": org}
        )["directory"][org]
        before_authority_store = deepcopy(auth.read_membership_store(node_a.home))
        before_authority_tailnet = before_authority_store["tailnets"][space_id]

        before_joiner_orgs = probes.daemon_request(node_b.daemon, "org.list", {})["orgs"]
        assert before_joiner_orgs == []
        before_joiner_spaces = sorted(
            str(item.get("name"))
            for item in probes.daemon_request(node_b.daemon, "orgfs.spaces", {})["spaces"]
        )
        before_joiner_state = probes.assert_no_peer_state(
            node_b.daemon, step="kp365-before", item="device-b"
        )
        before_joiner_org_files = _relative_tree(node_b.home / "state" / "org")
        before_joiner_tailnet_files = _relative_tree(node_b.home / "tailnet")

        with pytest.raises(RequestPortError) as caught:
            daemon_request_once(
                "org.join",
                {"link": link},
                socket_path=node_b.daemon.root / "state" / "daemon.sock",
                timeout=60.0,
            )
        assert caught.value.code == "MEMBER_CONFLICT"

        after_dir_members = probes.daemon_request(
            node_a.daemon, "orgfs.members", {"spaceId": space_id}
        )
        after_acl_members = probes.daemon_request(
            node_a.daemon, "orgfs.members", {"spaceId": acl_space_id}
        )
        after_network = probes.daemon_request(
            node_a.daemon, "org.network", {"org": org}
        )["directory"][org]
        after_authority_store = auth.read_membership_store(node_a.home)
        after_authority_tailnet = after_authority_store["tailnets"][space_id]

        assert after_dir_members == before_dir_members
        assert after_acl_members == before_acl_members
        assert after_network == before_network
        assert after_authority_tailnet["revision"] == before_authority_tailnet["revision"]
        assert after_authority_tailnet["members"] == before_authority_tailnet["members"]
        assert node_b.device.device_id not in after_authority_tailnet["members"]
        assert after_authority_tailnet["invites"] == before_authority_tailnet["invites"]

        after_joiner_orgs = probes.daemon_request(node_b.daemon, "org.list", {})["orgs"]
        after_joiner_spaces = sorted(
            str(item.get("name"))
            for item in probes.daemon_request(node_b.daemon, "orgfs.spaces", {})["spaces"]
        )
        after_joiner_state = probes.assert_no_peer_state(
            node_b.daemon, step="kp365-after", item="device-b"
        )
        assert after_joiner_orgs == []
        assert org not in after_joiner_spaces
        assert f"{org}-acl" not in after_joiner_spaces
        assert after_joiner_spaces == before_joiner_spaces
        assert after_joiner_state == before_joiner_state
        assert _relative_tree(node_b.home / "state" / "org") == before_joiner_org_files
        expected_receipt_rel = str(
            receipt_path(node_b.home, space_id).relative_to(node_b.home / "tailnet")
        )
        after_joiner_tailnet_files = _relative_tree(node_b.home / "tailnet")
        unexpected_tailnet_files = sorted(
            set(after_joiner_tailnet_files)
            - set(before_joiner_tailnet_files)
            - {expected_receipt_rel}
        )
        assert unexpected_tailnet_files == []
        receipt_file = receipt_path(node_b.home, space_id)
        if receipt_file.is_file():
            receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
            assert receipt.get("state") == "pending"
            assert (receipt.get("lastError") or {}).get("code") == "MEMBER_CONFLICT"
        assert auth.read_membership_store(node_b.home).get("tailnets", {}) == {}


def test_existing_non_owner_member_second_device_reconciliation_returns_member_conflict(
    tmp_path: Path,
) -> None:
    """Authority reconciliation rejects a second device for an already-seated member with MEMBER_CONFLICT."""

    app = _make_app(tmp_path, store_dir=tmp_path / "orgfs-store")
    try:
        fs = app._orgfs_runtime.facade
        root, acl = _create_bound_org(app, "group-kp365-member")
        sidecar = FakeMembershipSidecar(owner=ALICE_OWNER)
        app._forwarding_supervisor = sidecar

        bob_dev_1 = member("bob", "bob-dev-1")
        bob_dev_1["clientPublicByServer"][sidecar.local["serverPublic"]] = key("bob-peer-1")
        bob_dev_2 = member("bob", "bob-dev-2")
        bob_dev_2["clientPublicByServer"][sidecar.local["serverPublic"]] = key("bob-peer-2")
        sidecar.seed(root, members=[sidecar.local, bob_dev_1])

        first_decision = {
            "inviteId": "inv-bob-1",
            "generation": "gen-bob-1",
            "tailnetId": root,
            "spaceId": root,
            "state": "redeemed",
            "owner": "bob",
            "boundSubject": BOB_UID,
            "deviceId": "bob-dev-1",
            "peer": key("bob-peer-1"),
            "masterPublic": bob_dev_1["masterPublic"],
            "serverPublic": bob_dev_1["serverPublic"],
        }
        write_issuance_state(
            app.mobe_home,
            {
                "spaceId": root,
                "tailnetId": root,
                "storedInviteId": "inv-bob-1",
                "operationId": "gen-bob-1",
                "sub": BOB_UID,
                "preferredUsername": "bob",
                "devicePublicKey": key("bob-peer-1"),
                "inviteStored": True,
                "token": "fixture-1",
                "tokenDigest": "fixture-1",
                "expiresAtMs": 1,
            },
        )
        decisions: list[dict[str, object]] = [dict(first_decision)]
        withdrawn_calls: list[dict[str, object]] = []
        original_request = sidecar.membership_request

        def request(op, params, *, timeout=None):
            if op == "invite-decisions":
                return {"decisions": [dict(item) for item in decisions], "next": ""}
            if op == "invite-withdraw":
                withdrawn_calls.append(dict(params))
                for item in decisions:
                    if item["inviteId"] == params["inviteId"]:
                        item["state"] = "withdrawn"
                return {"withdrawn": True, "consumed": True}
            return original_request(op, params, timeout=timeout)

        sidecar.membership_request = request
        app._tailnet_service._rpc.request = lambda op, params, *, deadline: (
            sidecar.membership_request(op, params, timeout=deadline)
        )

        reconcile_invitations(app)
        assert _active_modes(fs, root)["user:bob"] == "rw"
        assert _active_modes(fs, acl)["user:bob"] == "ro"
        before_dir_row = _row(fs, root, "user:bob")
        before_acl_row = _row(fs, acl, "user:bob")
        assert before_dir_row is not None and before_acl_row is not None

        direct_result = admit_org_member(
            app,
            tailnet_id=root,
            space_id=root,
            invite_id="inv-bob-2",
            generation="gen-bob-2",
            owner="bob",
            bound_subject=BOB_UID,
            device_id="bob-dev-2",
            peer=key("bob-peer-2"),
        )
        assert direct_result == "NO_WRITE_MEMBER_CONFLICT"

        sidecar.tailnets[root]["members"]["bob-dev-2"] = deepcopy(bob_dev_2)
        second_decision = {
            "inviteId": "inv-bob-2",
            "generation": "gen-bob-2",
            "tailnetId": root,
            "spaceId": root,
            "state": "redeemed",
            "owner": "bob",
            "boundSubject": BOB_UID,
            "deviceId": "bob-dev-2",
            "peer": key("bob-peer-2"),
            "masterPublic": bob_dev_2["masterPublic"],
            "serverPublic": bob_dev_2["serverPublic"],
        }
        write_issuance_state(
            app.mobe_home,
            {
                "spaceId": root,
                "tailnetId": root,
                "storedInviteId": "inv-bob-2",
                "operationId": "gen-bob-2",
                "sub": BOB_UID,
                "preferredUsername": "bob",
                "devicePublicKey": key("bob-peer-2"),
                "inviteStored": True,
                "token": "fixture-2",
                "tokenDigest": "fixture-2",
                "expiresAtMs": 1,
            },
        )
        decisions.append(dict(second_decision))

        reconcile_invitations(app)
        assert _row(fs, root, "user:bob") == before_dir_row
        assert _row(fs, acl, "user:bob") == before_acl_row
        assert any(
            call.get("inviteId") == "inv-bob-2" and call.get("generation") == "gen-bob-2"
            for call in withdrawn_calls
        )
    finally:
        _close_app(app)
