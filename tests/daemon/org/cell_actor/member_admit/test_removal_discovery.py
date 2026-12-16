"""A verified seat can exist without an org Cell member. Discovery follows committed OrgFS removal."""

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from mobe.core.app.daemon_wiring.onboarding.org_registry import OrgRegistryLifecycle
from mobe.core.domain.cells.kinds.org.cell_actor.sync import lookup_owner_org_cell
from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_remove
from mobe.kernel import DaemonRequestError
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER
from tests.support.tailnet_membership import FakeMembershipSidecar, member

from .test_dm_roster import authority as authority
from .test_member_admit_callback import BOB_UID, _active_modes
from .test_same_account_second_device import _wire_sidecar

ORG = "group-dm"


@pytest.fixture
def committed(authority):
    app, space, acl, query = authority
    fs = app._orgfs_runtime.facade
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id=app.node_id)
    sidecar.seed(space, members=[sidecar.local, member("bob", "node-b")])
    _wire_sidecar(app, sidecar, [g["decision"] for g in query["grants"]], [])
    app.network_isolated = False
    cell = lookup_owner_org_cell(app, org=ORG)
    assert cell is not None and not cell.has_member(BOB_UID)
    assert all("user:bob" in _active_modes(fs, sid) for sid in (space, acl))
    writes = []
    visible = {(space, BOB_UID.removeprefix("u."))}

    def remove(org_id, uid):
        assert all("user:bob" not in _active_modes(fs, sid) for sid in (space, acl))
        writes.append((org_id, uid))
        visible.discard((org_id, uid))

    registry = SimpleNamespace(get_org=lambda _: SimpleNamespace(creator=app.user_id), remove_member=remove)
    admission = SimpleNamespace(app=app, org_registry_claim=lambda: registry)
    app.org_request_admission = admission
    admission.registry_lifecycle = OrgRegistryLifecycle(admission)
    return app, space, visible, writes


def confirmation(app, user):
    args = {"org": ORG, "user": user}
    preview = ipc_org_remove(app, args)
    return dict(args, confirmed=True, operationId=preview["operationId"], deviceIds=preview["deviceIds"])


@pytest.mark.parametrize("user", ["bob", "user:bob"])
def test_verified_join_disappears_from_discovery_once_after_commit(committed, user):
    app, space, visible, writes = committed
    confirm = confirmation(app, user)
    assert visible and not writes
    assert ipc_org_remove(app, confirm)["phase"] == "complete"
    assert not visible
    with pytest.raises(DaemonRequestError) as replay:
        ipc_org_remove(app, confirm)
    assert replay.value.code == "REMOVAL_CONFIRMATION_STALE"
    with pytest.raises(DaemonRequestError) as repeat:
        ipc_org_remove(app, confirmation(app, user))
    assert repeat.value.code == "REMOVAL_CONFIRMATION_STALE"
    assert writes == [(space, BOB_UID.removeprefix("u."))]


@pytest.mark.parametrize("unknown", ["unknown", BOB_UID, "user:" + BOB_UID])
def test_unknown_member_cannot_change_discovery(committed, unknown):
    app, _, visible, writes = committed
    assert ipc_org_remove(app, confirmation(app, unknown))["phase"] == "complete"
    assert visible and not writes


def test_duplicate_confirmations_publish_one_discovery_removal(committed):
    app, space, visible, writes = committed
    args = confirmation(app, "bob")

    def confirm(_):
        try:
            return ipc_org_remove(app, args)["phase"]
        except DaemonRequestError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(confirm, range(2)))
    assert sorted(receipts) == ["REMOVAL_CONFIRMATION_STALE", "complete"]
    assert not visible
    assert writes == [(space, BOB_UID.removeprefix("u."))]


def test_fresh_seat_cannot_reuse_an_old_redemption(committed):
    app, space, visible, writes = committed
    fs = app._orgfs_runtime.facade
    fs.remove_member(space, "user:bob")
    fs.invite(space, "user:bob", "rw")
    assert ipc_org_remove(app, confirmation(app, "bob"))["phase"] == "complete"
    assert visible and not writes


@pytest.mark.parametrize("damage", ["different-subject", "missing-issuance", "not-completed", "wrong-acl-version", "corrupt-issuance", "competing-subject"])
def test_unverified_membership_cannot_remove_an_index_entry(committed, damage):
    app, _, visible, writes = committed
    args = confirmation(app, "bob")
    path, = (app.mobe_home / "state" / "org" / "member-admit" / "invites").glob("*.json")
    row = json.loads(path.read_text())
    if damage == "corrupt-issuance":
        issuance, = (app.mobe_home / "state").rglob("issuances/*.json")
        issuance.write_text("invalid")
    elif damage == "competing-subject":
        from mobe.core.app.application.netendpoints.org_admission import redemption_key

        invite = "stale"
        copy = path.with_name(redemption_key(row["spaceId"], invite) + ".json")
        copy.write_text(json.dumps({**row, "boundSubject": app.user_id, "inviteId": invite}))
    elif damage == "different-subject":
        row["boundSubject"] = app.user_id
    elif damage == "missing-issuance":
        row["generation"] = "other"
    elif damage == "not-completed":
        row["state"] = "pending"
    else:
        row["aclAddedAt"] = "2020-01-01T00:00:00Z"
    path.write_text(json.dumps(row))
    if damage == "corrupt-issuance":
        with pytest.raises(DaemonRequestError) as corrupt:
            ipc_org_remove(app, args)
        assert corrupt.value.code == "AUTHORITY_UNREACHABLE"
    else:
        assert ipc_org_remove(app, args)["phase"] == "complete"
    assert visible and not writes
