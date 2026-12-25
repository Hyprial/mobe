"""A seat without an account record belongs to the verified username that uses it first."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
from mobe.core.app.application.netendpoints.org_admission import (
    admit_org_member,
    precheck_org_member_admission,
)
from mobe.core.app.application.netendpoints.reconciliation.seats import pinned_seat_subject
from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
from mobe.core.domain.cells.kinds.org.network.request.store import read_issuance_state
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER
from tests.support.tailnet_membership import FakeMembershipSidecar, key, member

from ..test_dm_roster import _grant, _identity
from ..test_member_admit_callback import (
    BOB_UID,
    CAROL_UID,
    _close_app,
    _create_bound_org,
    _make_app,
    _row,
)
from ..test_same_account_second_device import _record_issuance

BOB = BOB_UID.removeprefix("u.")
CAROL = CAROL_UID.removeprefix("u.")


@pytest.fixture
def unbound(tmp_path: Path):
    """An organization whose member "bob" joined with an ordinary invitation."""
    app = _make_app(tmp_path, store_dir=tmp_path / "spaces")
    try:
        root, acl = _create_bound_org(app, "group-unbound")
        assert admit_org_member(
            app, tailnet_id=root, space_id=root, invite_id="inv-bob", generation="gen-bob",
            owner="bob", bound_subject="", device_id="bob-dev-1", peer=key("bob-1-peer"),
        ) == ""
        yield app, root, acl
    finally:
        _close_app(app)


def _precheck(app, root, subject):
    return precheck_org_member_admission(
        app, tailnet_id=root, space_id=root, owner="bob", verified_sub=subject,
    )


def _seat(app, root, acl):
    fs = app._orgfs_runtime.facade
    return {
        "spaceId": root, "aclSpaceId": acl, "principal": "user:bob",
        "dirAddedAt": _row(fs, root, "user:bob").added_at,
        "aclAddedAt": _row(fs, acl, "user:bob").added_at,
    }


def test_first_verified_device_fixes_the_account(unbound):
    app, root, acl = unbound
    assert _precheck(app, root, BOB) == ""
    assert pinned_seat_subject(app.mobe_home, _seat(app, root, acl), "bob") is None
    _record_issuance(
        app, root=root, space_id=root, invite_id="inv-2", generation="gen-2", acl=acl,
        sub=BOB, owner="bob", peer=key("bob-2-peer"),
    )
    assert _precheck(app, root, BOB) == ""
    assert _precheck(app, root, CAROL) == "MEMBER_CONFLICT"
    assert pinned_seat_subject(app.mobe_home, _seat(app, root, acl), "bob") == BOB


def test_unreadable_issuance_defers_instead_of_accepting(unbound):
    app, root, acl = unbound
    _record_issuance(
        app, root=root, space_id=root, invite_id="inv-2", generation="gen-2", acl=acl,
        sub=BOB, owner="bob", peer=key("bob-2-peer"),
    )
    path, = (app.mobe_home / "state/org/request-mailbox/issuances").glob("*.json")
    path.rename(path.with_name("misplaced.json"))
    assert _precheck(app, root, BOB) == "AUTHORITY_UNREACHABLE"


def test_issuer_records_the_account_and_keeps_the_seat(unbound):
    app, root, acl = unbound
    fs = app._orgfs_runtime.facade
    before = [fs.read_space_members(space) for space in (root, acl)]
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id=app.node_id, now_ms=None)
    sidecar.optional_fields = {
        **sidecar.optional_fields,
        "invite-create": {"boundOwner", "boundSubject", "boundClientPublic", "existingMember"},
    }
    sidecar.seed(root, members=[sidecar.local, member("bob", "bob-dev-1")])
    app.network_isolated = False
    app._forwarding_supervisor = sidecar
    created = []

    def request(op, params, *, deadline):
        if op == "invite-create":
            created.append(dict(params))
        return sidecar.membership_request(op, params, timeout=deadline)

    app._tailnet_service._rpc.request = request
    app._sidecar_mailbox = SimpleNamespace(mailbox_seal=lambda **_: {"ciphertext": "sealed" * 4})
    issue = OrgRequestAdmission(app, lambda *args: None, None).authority_ports.issuer.issue_and_encrypt

    def fields(name, subject):
        return {
            "operation_id": f"op-{name}", "org": "group-unbound", "space_id": root, "tailnet_id": root,
            "mailbox_id": "test-mailbox", "verified_sub": subject, "preferred_username": "bob",
            "device_public_key": key(name), "request_id": f"request-{name}",
        }

    issue(**fields("second", BOB))
    assert read_issuance_state(app.mobe_home, root, "op-second")["seatVersion"]["sub"] == BOB
    assert [row["existingMember"] for row in created] == [True]
    with pytest.raises(OrgNetworkError) as refused:
        issue(**fields("other-account", CAROL))
    assert refused.value.code == "MEMBER_CONFLICT"
    issue(**fields("third", BOB))
    assert len(created) == 2
    assert [fs.read_space_members(space) for space in (root, acl)] == before


def test_dm_roster_lists_the_verified_device(unbound):
    app, root, acl = unbound
    local, second = member(ALICE_OWNER, app.node_id), member("bob", "bob-dev-2")
    second["clientPublicByServer"][local["serverPublic"]] = key("bob-2-peer")
    query = {"authority": _identity(local), "tailnetRevision": 1, "grants": []}
    _grant(app, query, root, root, second, existing_acl=acl)
    reply = _ForwardingOpsMixin._serve_dm_roster(app, root, root, "bob-dev-2", query)
    seat = _seat(app, root, acl)
    assert [row for row in reply["seats"] if row["deviceId"] == "bob-dev-2"] == [{
        "deviceId": "bob-dev-2", "uid": BOB_UID,
        "addedAt": seat["dirAddedAt"], "aclAddedAt": seat["aclAddedAt"],
    }]


@pytest.mark.parametrize("change", ["missing", "unreadable", "pending", "withdrawn"])
def test_a_device_grant_alone_does_not_prove_the_seat(unbound, change):
    app, root, acl = unbound
    local, second = member(ALICE_OWNER, app.node_id), member("bob", "bob-dev-2")
    second["clientPublicByServer"][local["serverPublic"]] = key("bob-2-peer")
    query = {"authority": _identity(local), "tailnetRevision": 1, "grants": []}
    _grant(app, query, root, root, second, existing_acl=acl)
    record, = (app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    if change == "missing":
        record.unlink()
    elif change == "unreadable":
        record.write_text("{")
    else:
        record.write_text(json.dumps({**json.loads(record.read_text()), "state": change}))
    assert _ForwardingOpsMixin._serve_dm_roster(app, root, root, "bob-dev-2", query) is None


def test_an_older_record_without_an_account_field_is_unbound(unbound):
    app, root, acl = unbound
    record, = (app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    old = {k: v for k, v in json.loads(record.read_text()).items() if k not in ("generation", "boundSubject")}
    record.write_text(json.dumps({**old, "version": 1}))
    _record_issuance(
        app, root=root, space_id=root, invite_id="inv-2", generation="gen-2", acl=acl,
        sub=BOB, owner="bob", peer=key("bob-2-peer"),
    )
    assert _precheck(app, root, CAROL) == "MEMBER_CONFLICT"
    assert pinned_seat_subject(app.mobe_home, _seat(app, root, acl), "bob") == BOB


def test_an_unfinished_removal_admits_no_further_device(unbound):
    app, root, _ = unbound
    record, = (app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    record.write_text(json.dumps({**json.loads(record.read_text()), "state": "withdrawn"}))
    assert _precheck(app, root, BOB) == "MEMBER_CONFLICT"
