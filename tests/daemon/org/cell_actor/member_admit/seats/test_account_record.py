"""A device admitted without an account gets one on record from its own account proof."""

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
from mobe.core.app.application.netendpoints.org_admission import (
    _space_roles_strict,
    admit_org_member,
    precheck_org_member_admission,
)
from mobe.core.app.application.netendpoints.reconciliation import reconcile_invitations
from mobe.core.app.application.netendpoints.reconciliation.seats import pinned_seat_subject
from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_remove
from mobe.core.domain.cells.kinds.org.network.request.store import read_issuance_state
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.kernel import DaemonRequestError
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER
from tests.support.tailnet_membership import FakeMembershipSidecar, key, member

from ..test_dm_roster import _identity
from ..test_member_admit_callback import BOB_UID, CAROL_UID, _close_app, _create_bound_org, _make_app, _row
from ..test_same_account_second_device import _decision, _record_issuance, _wire_sidecar
from .test_roster_content import _answer, _content, _evidence

BOB = BOB_UID.removeprefix("u.")
CAROL = CAROL_UID.removeprefix("u.")
PEER = key("bob-peer")


class Rig:
    def __init__(self, app):
        self.app, self.decisions, self.withdrawn = app, [], []
        self.root, self.acl = _create_bound_org(app, "group-old")
        self.sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id=app.node_id, now_ms=None)
        self.device = member("bob", "bob-dev")
        self.device["clientPublicByServer"][self.sidecar.local["serverPublic"]] = PEER
        self.sidecar.seed(self.root, members=[self.sidecar.local, self.device])
        _wire_sidecar(app, self.sidecar, self.decisions, self.withdrawn)
        app.network_isolated = False
        self.join(self.root)

    def join(self, space, attempt=""):
        """Join with an ordinary invitation, which carries no account."""
        invite, generation = f"inv-{space}{attempt}", f"gen-{space}{attempt}"
        self.decisions.append(_decision(
            root=self.root, space_id=space, invite_id=invite, generation=generation,
            owner="bob", device=self.device, peer=PEER, bound_subject="",
        ))
        self.decisions[-1].pop("boundSubject", None)
        self.decisions.sort(key=lambda row: row["inviteId"])
        assert admit_org_member(
            self.app, tailnet_id=self.root, space_id=space, invite_id=invite, generation=generation,
            owner="bob", bound_subject="", device_id="bob-dev", peer=PEER,
        ) == ""

    def child(self, name="group-old-child"):
        return _create_bound_org(
            self.app, name, parent="group-old", parent_space_id=self.root, tailnet_id=self.root,
        )

    def record(self, subject=BOB, owner="bob", peer=PEER):
        from mobe.core.app.application.netendpoints.reconciliation.account_records import record_account

        return record_account(
            self.app, tailnet_id=self.root, owner=owner, verified_sub=subject, device_public_key=peer,
        )

    def marked(self, space=None):
        """Devices whose account the daemon vouches for."""
        self.roster(space, self.app.node_id)
        return {row["deviceId"] for row in self.reply["seats"] if row.get("accountVerified") is True}

    def roster(self, space=None, requester="bob-dev"):
        query = {
            "authority": _identity(self.sidecar.local), "tailnetRevision": 1,
            "grants": [{"decision": deepcopy(row), "existingMember": False} for row in self.decisions],
        }
        reply = _ForwardingOpsMixin._serve_dm_roster(self.app, self.root, space or self.root, requester, query)
        self.reply = reply
        return None if reply is None else {row["deviceId"]: row["uid"] for row in reply["seats"]}

    def files(self):
        root = self.app.mobe_home / "state/org"
        return {p: p.read_bytes() for p in root.rglob("*.json") if "accounts" not in p.parts}


@pytest.fixture
def old(tmp_path: Path):
    app = _make_app(tmp_path, store_dir=tmp_path / "spaces")
    try:
        yield Rig(app)
    finally:
        _close_app(app)


def _accounts(rig):
    return list((rig.app.mobe_home / "state/org/member-admit/accounts").glob("*.json"))


@pytest.fixture
def attached(old):
    assert _accounts(old) == []
    device = member("bob", "bob-later")
    peer = key("bob-later-peer")
    device["clientPublicByServer"][old.sidecar.local["serverPublic"]] = peer
    assert precheck_org_member_admission(
        old.app, tailnet_id=old.root, space_id=old.root, owner="bob", verified_sub=BOB,
    ) == ""
    invite, generation = "later-invite", "later-grant"
    _record_issuance(
        old.app, root=old.root, space_id=old.root, owner="bob", invite_id=invite,
        generation=generation, peer=peer, sub=BOB, acl=old.acl,
    )
    old.decisions.append(_decision(
        root=old.root, space_id=old.root, owner="bob", invite_id=invite,
        generation=generation, peer=peer, device=device, bound_subject=BOB,
    ))
    old.sidecar.seed(old.root, members=[old.sidecar.local, old.device, device])
    reconcile_invitations(old.app)
    assert old.withdrawn == []
    return old


def _remove(rig, device=None):
    args = {"org": "group-old", "user": "bob"}
    preview = ipc_org_remove(rig.app, args if device is None else {**args, "deviceIds": [device]})
    result = ipc_org_remove(rig.app, {
        **args, "confirmed": True, "operationId": preview["operationId"], "deviceIds": preview["deviceIds"],
    })
    assert result["phase"] == "complete"
    if device is not None:
        assert result["deviceIds"] == [device]
    return result


def _seat_rows(rig):
    fs = rig.app._orgfs_runtime.facade
    directory = _row(fs, rig.root, "user:bob")
    acl = _row(fs, rig.acl, "user:bob")
    assert directory is not None and acl is not None
    return directory, acl


@pytest.mark.parametrize("removed,kept", [("bob-dev", "bob-later"), ("bob-later", "bob-dev")], ids=["first", "later"])
def test_device_removal_preserves_an_ordinary_seat(attached, removed, kept):
    fs = attached.app._orgfs_runtime.facade
    before = _seat_rows(attached)
    assert [(row.mode, row.removed_at) for row in before] == [("rw", None), ("ro", None)]
    assert _remove(attached, removed)["remainingDeviceIds"] == [kept]
    assert _seat_rows(attached) == before

    reconcile_invitations(attached.app)

    assert _seat_rows(attached) == before
    assert _space_roles_strict(fs, attached.root, before[0].added_by, member_modes=("rw", "ro"))["bob"] == "member"
    assert attached.withdrawn == []
    devices = attached.sidecar.tailnets[attached.root]["members"]
    assert devices[kept]["state"] == "active"
    assert devices[kept]["clientPublicByServer"]
    assert devices[removed]["state"] == "tombstone"
    assert devices[removed]["clientPublicByServer"] == {}


def test_removing_devices_one_at_a_time_preserves_the_seat(attached):
    before = _seat_rows(attached)
    assert _remove(attached, "bob-later")["remainingDeviceIds"] == ["bob-dev"]
    reconcile_invitations(attached.app)
    assert _seat_rows(attached) == before

    assert _remove(attached, "bob-dev")["remainingDeviceIds"] == []
    reconcile_invitations(attached.app)
    assert _seat_rows(attached) == before
    assert attached.withdrawn == []
    devices = attached.sidecar.tailnets[attached.root]["members"]
    assert all(devices[device]["state"] == "tombstone" for device in ("bob-dev", "bob-later"))


def test_whole_member_removal_with_an_attached_device(attached):
    _remove(attached)
    reconcile_invitations(attached.app)

    assert all(row.removed_at is not None for row in _seat_rows(attached))
    devices = attached.sidecar.tailnets[attached.root]["members"]
    assert all(devices[device]["state"] == "tombstone" for device in ("bob-dev", "bob-later"))
    assert attached.decisions[1]["state"] == "withdrawn"


@pytest.mark.parametrize("retry", [False, True], ids=["reconcile", "retry"])
def test_interrupted_whole_member_removal_clears_the_seat(attached, monkeypatch, retry):
    app = attached.app
    before = _seat_rows(attached)
    assert _remove(attached, "bob-dev")["remainingDeviceIds"] == ["bob-later"]
    reconcile_invitations(app)
    assert _seat_rows(attached) == before

    args = {"org": "group-old", "user": "user:bob"}
    preview = ipc_org_remove(app, args)
    confirm = {
        **args, "confirmed": True, "operationId": preview["operationId"], "deviceIds": preview["deviceIds"],
    }

    def fail_directory_write(space_id, user):
        assert (space_id, user) == (attached.root, args["user"])
        raise OrgFsError("storage-unavailable", {"message": "injected directory write failure"})

    with monkeypatch.context() as patch:
        patch.setattr(app._orgfs_runtime.facade, "remove_member", fail_directory_write)
        with pytest.raises(DaemonRequestError) as error:
            ipc_org_remove(app, confirm)
    assert error.value.code == "storage-unavailable"
    grant = read_issuance_state(app.mobe_home, attached.root, "later-grant")
    assert grant is not None
    assert grant["seatWithdrawal"] == "complete"
    assert grant["withdrawalRemovalId"] == preview["operationId"]
    assert _seat_rows(attached) == before

    if retry:
        assert ipc_org_remove(app, confirm)["phase"] == "complete"
    else:
        reconcile_invitations(app)

    assert all(row.removed_at is not None for row in _seat_rows(attached))


def test_last_device_without_an_account_still_loses_its_seat(old):
    assert _accounts(old) == []
    assert _remove(old, "bob-dev")["remainingDeviceIds"] == []
    assert all(row.removed_at is None for row in _seat_rows(old))
    reconcile_invitations(old.app)
    assert all(row.removed_at is not None for row in _seat_rows(old))


@pytest.mark.parametrize("damaged", [False, True], ids=["recorded", "unreadable"])
def test_device_removal_preserves_seat_with_account_record(old, damaged):
    assert old.record() == ""
    if damaged:
        path, = _accounts(old)
        path.write_text("{", encoding="utf-8")
    before = _seat_rows(old)
    assert _remove(old, "bob-dev")["remainingDeviceIds"] == []
    reconcile_invitations(old.app)

    assert _seat_rows(old) == before
    assert old.decisions[0]["state"] == "redeemed"
    assert old.sidecar.tailnets[old.root]["members"]["bob-dev"]["state"] == "tombstone"


def test_a_proven_device_enters_the_roster_and_nothing_else_changes(old):
    fs = old.app._orgfs_runtime.facade
    assert "bob-dev" not in old.roster()
    assert old.marked() == set()
    before = old.files(), [fs.read_space_members(space) for space in (old.root, old.acl)]
    assert old.record() == ""
    assert old.roster() == {old.app.node_id: old.roster()[old.app.node_id], "bob-dev": BOB_UID}
    assert old.marked() == {"bob-dev"}
    assert (old.files(), [fs.read_space_members(space) for space in (old.root, old.acl)]) == before
    assert old.record() == ""
    assert len(_accounts(old)) == 1


def test_the_device_without_an_account_is_told_that_it_is_missing(old):
    assert old.roster() is not None and "bob-dev" not in old.roster()
    assert old.roster(requester="never-joined") is None


def test_the_recorded_account_also_admits_its_later_devices_only(old):
    assert old.record() == ""
    check = lambda subject: precheck_org_member_admission(  # noqa: E731
        old.app, tailnet_id=old.root, space_id=old.root, owner="bob", verified_sub=subject,
    )
    assert (check(BOB), check(CAROL)) == ("", "MEMBER_CONFLICT")
    fs = old.app._orgfs_runtime.facade
    seat = {
        "spaceId": old.root, "aclSpaceId": old.acl, "principal": "user:bob",
        "dirAddedAt": _row(fs, old.root, "user:bob").added_at, "aclAddedAt": _row(fs, old.acl, "user:bob").added_at,
    }
    assert pinned_seat_subject(old.app.mobe_home, seat, "bob") == BOB


@pytest.mark.parametrize("claim,code", [
    ({"peer": key("another-device")}, "MEMBER_UNKNOWN"),
    ({"owner": "carol", "subject": CAROL}, "MEMBER_UNKNOWN"),
])
def test_another_device_or_username_records_nothing(old, claim, code):
    assert old.record(**claim) == code
    assert _accounts(old) == []
    assert "bob-dev" not in old.roster()


def test_a_recorded_account_is_never_replaced(old):
    assert old.record() == ""
    saved = _accounts(old)[0].read_bytes()
    assert old.record(subject=CAROL) == "MEMBER_CONFLICT"
    assert _accounts(old)[0].read_bytes() == saved
    assert old.roster()["bob-dev"] == BOB_UID


def test_a_removed_device_records_nothing(old):
    old.sidecar.tailnets[old.root]["members"]["bob-dev"]["state"] = "tombstone"
    assert old.record() == "MEMBER_UNKNOWN"
    assert _accounts(old) == []


def test_a_removed_seat_records_nothing(old):
    fs = old.app._orgfs_runtime.facade
    for space in (old.root, old.acl):
        fs.remove_member(space, "user:bob")
    assert old.record() == "MEMBER_REVOKED"
    assert _accounts(old) == []


def test_parent_and_joined_sub_organization_are_recorded_together(old):
    joined, _ = old.child()
    other, _ = old.child("group-old-other")
    old.join(joined)
    assert "bob-dev" not in old.roster(joined)
    assert old.record() == ""
    assert old.roster()["bob-dev"] == old.roster(joined)["bob-dev"] == BOB_UID
    assert old.marked(joined) == {"bob-dev"}
    assert len(_accounts(old)) == 2
    assert old.roster(other) is None


def test_a_sub_organization_that_cannot_be_recorded_stays_without_the_account(old):
    joined, acl = old.child()
    old.join(joined)
    fs = old.app._orgfs_runtime.facade
    for space, mode in ((joined, "rw"), (acl, "ro")):
        fs.remove_member(space, "user:bob")
        fs.invite(space, "user:bob", mode)
    assert old.record() == ""
    assert old.marked() == {"bob-dev"}
    assert old.marked(joined) == set()
    assert len(_accounts(old)) == 1


def test_an_interrupted_recording_finishes_on_the_next_request(old, monkeypatch):
    from mobe.core.app.application.netendpoints.reconciliation import account_records

    joined, _ = old.child()
    old.join(joined)
    write, written = account_records.write_account_record, []

    def interrupted(*args):
        if written:
            raise OSError("disk full")
        written.append(write(*args))

    monkeypatch.setattr(account_records, "write_account_record", interrupted)
    assert old.record() == "AUTHORITY_UNREACHABLE"
    monkeypatch.undo()
    assert len(written) == len(_accounts(old)) == 1
    reconcile_invitations(old.app)
    assert old.withdrawn == []
    assert old.record() == ""
    assert old.roster(joined)["bob-dev"] == BOB_UID


def test_reconciliation_leaves_a_recorded_device_alone_and_still_removes_it(old):
    assert old.record() == ""
    reconcile_invitations(old.app)
    assert old.withdrawn == []
    assert old.roster()["bob-dev"] == BOB_UID
    old.decisions[0]["state"] = "withdrawn"
    reconcile_invitations(old.app)
    assert _row(old.app._orgfs_runtime.facade, old.root, "user:bob").removed_at is not None
    old.decisions[0]["state"] = "redeemed"
    assert "bob-dev" not in (old.roster() or {})


def test_a_record_of_an_earlier_membership_proves_nothing(old):
    assert old.record() == ""
    fs = old.app._orgfs_runtime.facade
    for space, mode in ((old.root, "rw"), (old.acl, "ro")):
        fs.remove_member(space, "user:bob")
        fs.invite(space, "user:bob", mode)
    assert old.roster() is None
    assert set(old.roster(requester=old.app.node_id)) == {old.app.node_id}
    assert old.marked() == set()


def test_a_device_that_joins_again_can_belong_to_another_account(old):
    assert old.record() == ""
    fs = old.app._orgfs_runtime.facade
    for space in (old.root, old.acl):
        fs.remove_member(space, "user:bob")
    assert old.marked() == set()
    old.join(old.root, "-again")
    assert "bob-dev" not in old.roster()
    assert old.marked() == set()
    assert old.record(subject=CAROL) == ""
    assert old.roster()["bob-dev"] == CAROL_UID
    assert old.record(subject=BOB) == "MEMBER_CONFLICT"


def test_the_admission_itself_wins_over_a_differing_account_record(old):
    from mobe.core.app.application.netendpoints.reconciliation.seats import admitted_account

    assert old.record() == ""
    record, = (old.app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    admission = json.loads(record.read_text())
    assert admitted_account(old.app.mobe_home, admission) == BOB
    assert admitted_account(old.app.mobe_home, {**admission, "boundSubject": CAROL}) == CAROL
    assert admitted_account(old.app.mobe_home, {**admission, "dirAddedAt": "another-time"}) is None


@pytest.mark.parametrize("field,value", [
    ("peer", key("another-device")), ("deviceId", "another-dev"), ("dirAddedAt", "2020-01-01T00:00:00Z"),
    ("aclAddedAt", "2020-01-01T00:00:00Z"), ("inviteId", "another-invite"), ("uid", "user:carol"),
])
def test_a_record_that_names_anything_else_gives_no_mark(old, field, value):
    assert old.record() == ""
    path, = _accounts(old)
    path.write_text(json.dumps({**json.loads(path.read_text()), field: value}))
    assert old.marked() == set()


def test_only_the_managing_device_records_and_marks(old):
    old.sidecar.tailnets[old.root]["authority"]["deviceId"] = "bob-dev"
    assert old.record() == "AUTHORITY_UNREACHABLE"
    assert _accounts(old) == []


def test_endless_invitation_pages_end_at_the_time_limit(old, monkeypatch):
    from mobe.core.app.application.netendpoints.reconciliation import account_records

    now, pages = [0.0], []

    def page(network, after):
        now[0] += 1.0
        pages.append(after)
        return [], f"page-{len(pages)}"

    monkeypatch.setattr(account_records, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(old.app._tailnet_service, "invitation_decisions", page)
    assert old.record() == "AUTHORITY_UNREACHABLE"
    assert len(pages) == 10
    assert _accounts(old) == []


@pytest.mark.parametrize("damage", ["{", "[]", '{"version": 1}'])
def test_a_damaged_record_affects_only_its_device(old, damage):
    assert old.record() == ""
    _accounts(old)[0].write_text(damage)
    assert set(old.roster(requester=old.app.node_id)) == {old.app.node_id}
    assert old.marked() == set()
    assert old.record() == "AUTHORITY_UNREACHABLE"


def test_an_admission_from_an_older_version_can_be_recorded(old):
    record, = (old.app.mobe_home / "state/org/member-admit/invites").glob("*.json")
    saved = json.loads(record.read_text())
    record.write_text(json.dumps(
        {**{k: v for k, v in saved.items() if k not in ("generation", "boundSubject")}, "version": 1}
    ))
    assert old.record() == ""
    assert old.roster()["bob-dev"] == BOB_UID


def test_the_signed_roster_content_leaves_a_recorded_account_empty(old):
    """The local evidence omits invitations without an account, so the record has nothing to join."""
    assert old.record() == ""
    assert (old.roster()["bob-dev"], old.marked()) == (BOB_UID, {"bob-dev"})
    query = {
        "authority": _identity(old.sidecar.local), "tailnetRevision": 1,
        "grants": [{"decision": deepcopy(row), "existingMember": False} for row in old.decisions],
    }
    evidence = _evidence(old.app, old.root, query, signing=("bob-dev",))
    evidence["query"]["grants"] = []
    _answer(old.app, evidence)
    content = _content(old.app, old.root)
    entry, = (item for item in content.devices if item.row.device == "bob-dev")
    assert content.read == (old.root,)
    assert (entry.row.uid, entry.row.spaces, entry.row.state) == (None, (), "active")
    assert (entry.admission, entry.root_seat) == (None, "held")
