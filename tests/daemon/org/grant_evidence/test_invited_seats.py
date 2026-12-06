from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import json
from threading import Barrier

import pytest

from mobe.core.runtime.ports import SpaceMember, SpaceMembersSnapshot

ISSUER = "https://issuer.example.test"
UID = "u.ou_" + "a" * 32
OTHER_UID = "u.ou_" + "b" * 32
PRINCIPAL = "user:" + UID
OWNER = "user:authority-owner"
NOW = 1_800_000_000


class InviteRecords:
    def __init__(self, invite):
        self.values = {invite.invite_id: invite}
        self.binds = 0

    def read(self, invite_id):
        return self.values.get(invite_id)

    def list_invitations(self):
        return tuple(self.values.values())

    def bind(self, invite, redemption):
        assert self.values[invite.invite_id] == invite
        self.binds += 1
        self.values[invite.invite_id] = replace(invite, redemption=redemption)


class CommittedSeats:
    def __init__(self):
        self.rows = {}
        self.writes = []
        self.interrupt_after = None

    def read_space_members(self, space_id):
        return SpaceMembersSnapshot(space_id, OWNER, "committed-view", self.rows.get(space_id, ()))

    def subject_row(self, space_id, principal=PRINCIPAL):
        return next((row for row in self.rows.get(space_id, ()) if row.principal == principal), None)

    def set_row(self, space_id, row):
        others = tuple(existing for existing in self.rows.get(space_id, ()) if existing.principal != row.principal)
        self.rows[space_id] = (*others, row)

    def invite_if_member_row(self, space_id, principal, mode, *, expected, added_at):
        assert self.subject_row(space_id, principal) == expected
        assert expected is None or expected.removed_at is not None
        row = SpaceMember(principal, mode, OWNER, added_at, None)
        self.set_row(space_id, row)
        self.writes.append((space_id, row.mode))
        if space_id == self.interrupt_after:
            self.interrupt_after = None
            raise OSError("injected interruption after committed row")
        return row


@pytest.fixture
def seat_case():
    from mobe.core.domain.cells.kinds.org.network.join.seats import OrgInviteSeats, OrgInviteSeatBinding

    binding = OrgInviteSeatBinding("group-root", "dir-root", "acl-root", None, "authority-device", OWNER, ISSUER)
    invite = OrgInviteSeats("invite-root", binding, NOW + 60)
    return InviteRecords(invite), CommittedSeats(), invite


def _redeem(case, *, binding=None, uid=UID, issuer=ISSUER, now=NOW):
    from mobe.core.domain.cells.kinds.org.network.join.seats import commit_invited_seats

    invites, seats, invite = case
    return commit_invited_seats(
        invites, seats, invite_id=invite.invite_id, binding=binding or invite.binding,
        issuer=issuer, uid=uid, now=now,
    )


@pytest.mark.parametrize("which", ["acl-root", "dir-root"])
def test_same_invite_recovers_a_commit_only_for_the_bound_subject(seat_case, which):
    from mobe.core.domain.cells.kinds.org.network.join.seats import OrgInviteSeatRejected

    invites, seats, invite = seat_case
    seats.interrupt_after = which
    with pytest.raises(OSError, match="injected interruption"):
        _redeem(seat_case)
    acl = seats.subject_row("acl-root")
    assert acl.principal == PRINCIPAL
    assert acl.mode == "ro"
    if which == "acl-root":
        assert seats.subject_row("dir-root") is None
    with pytest.raises(OrgInviteSeatRejected):
        _redeem(seat_case, uid=OTHER_UID)
    committed = _redeem(seat_case, now=NOW + 1)
    assert committed.row.mode == "rw"
    assert committed.row.added_at == acl.added_at
    assert seats.writes == [("acl-root", "ro"), ("dir-root", "rw")]
    assert invites.binds == 1
    assert invites.read(invite.invite_id).redemption.uid == UID


def test_concurrent_retries_share_one_redemption_and_two_seat_commits(seat_case):
    from mobe.core.domain.cells.kinds.org.network.join.seats import OrgInviteSeatRejected

    invites, seats, invite = seat_case
    entered = Barrier(2)

    def redeem():
        entered.wait(timeout=5)
        return _redeem(seat_case)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.submit(redeem), executor.submit(redeem)
        assert first.result(timeout=5) == second.result(timeout=5)
    assert invites.binds == 1
    assert seats.writes == [("acl-root", "ro"), ("dir-root", "rw")]
    duplicate = replace(invites.read(invite.invite_id), invite_id="duplicate-generation")
    invites.values[duplicate.invite_id] = duplicate
    for candidate in (invite, duplicate):
        with pytest.raises(OrgInviteSeatRejected):
            _redeem((invites, seats, candidate))
    assert invites.binds == 1
    assert seats.writes == [("acl-root", "ro"), ("dir-root", "rw")]


@pytest.mark.parametrize("space_id", ["acl-root", "dir-root"])
@pytest.mark.parametrize("replacement", [False, True], ids=["revoked", "new-generation"])
def test_old_invite_cannot_restore_revoked_or_replaced_seats(seat_case, space_id, replacement):
    from mobe.core.domain.cells.kinds.org.network.join.seats import OrgInviteSeatRejected

    _, seats, _ = seat_case
    _redeem(seat_case)
    old = seats.subject_row(space_id)
    changed = (
        replace(old, added_at="2028-01-01T01:00:00.000000Z") if replacement
        else replace(old, removed_at="2028-01-01T01:00:00.000000Z")
    )
    seats.set_row(space_id, changed)
    with pytest.raises(OrgInviteSeatRejected):
        _redeem(seat_case, now=NOW + 1)
    assert seats.subject_row(space_id) == changed
    assert seats.writes == [("acl-root", "ro"), ("dir-root", "rw")]


def test_fresh_invite_can_commit_after_both_prior_seats_are_revoked(seat_case):
    from mobe.core.domain.cells.kinds.org.network.join.seats import OrgInviteSeatRejected

    invites, seats, invite = seat_case
    old = _redeem(seat_case)
    for space_id in ("acl-root", "dir-root"):
        old_row = seats.subject_row(space_id)
        seats.set_row(space_id, replace(old_row, removed_at=old_row.added_at))
    fresh = replace(invite, invite_id="fresh-invite")
    invites.values[fresh.invite_id] = fresh
    assert _redeem((invites, seats, fresh)).row.added_at > old.row.added_at
    with pytest.raises(OrgInviteSeatRejected):
        _redeem(seat_case)


def test_fixed_target_issuer_and_expiry_are_checked_before_writing(seat_case):
    from mobe.core.domain.cells.kinds.org.network.join.seats import OrgInviteSeatRejected

    invites, seats, invite = seat_case
    invites.values[invite.invite_id] = replace(invite, target_uid=OTHER_UID)
    for claims in ({}, {"uid": OTHER_UID, "issuer": "https://untrusted.example.test"},
                   {"uid": OTHER_UID, "now": invite.expires_at}):
        with pytest.raises(OrgInviteSeatRejected):
            _redeem(seat_case, **claims)
    assert invites.binds == 0
    assert seats.writes == []
    assert _redeem(seat_case, uid=OTHER_UID).row.principal == "user:" + OTHER_UID


def test_root_and_child_invitations_keep_authority_and_both_spaces_distinct(seat_case):
    from mobe.core.domain.cells.kinds.org.network.join.seats import OrgInviteSeatRejected

    invites, seats, invite = seat_case
    child = replace(invite.binding, org="group-child", directory_space="dir-child", acl_space="acl-child",
                    parent_org="group-root")
    child_invite = replace(invite, invite_id="child-invite", binding=child)
    invites.values[child_invite.invite_id] = child_invite
    for binding in (child, replace(invite.binding, acl_space=child.acl_space),
                    replace(invite.binding, authority="other-device")):
        with pytest.raises(OrgInviteSeatRejected):
            _redeem(seat_case, binding=binding)
    assert seats.writes == []
    _redeem(seat_case)
    assert seats.subject_row(child.directory_space) is None
    _redeem((invites, seats, child_invite), uid=OTHER_UID)
    assert seats.subject_row(invite.binding.directory_space, "user:" + OTHER_UID) is None
    assert seats.subject_row(child.directory_space, "user:" + OTHER_UID).mode == "rw"


def test_preexisting_acl_row_cannot_be_adopted_by_unrelated_invite(seat_case):
    from mobe.core.domain.cells.kinds.org.network.join.seats import OrgInviteSeatRejected

    invites, seats, _ = seat_case
    seats.set_row("acl-root", SpaceMember(PRINCIPAL, "ro", OWNER, "2027-01-01T00:00:00.000000Z", None))
    with pytest.raises(OrgInviteSeatRejected):
        _redeem(seat_case)
    assert invites.binds == 0
    assert seats.writes == []


@pytest.mark.parametrize("failure", ["after-acl", "before-directory", "after-directory"])
def test_real_cas_and_invite_binding_survive_reopening_orgfs(tmp_path, monkeypatch, failure):
    from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore, OrgFsInviteSeatRecords
    from mobe.core.domain.cells.kinds.org.network.join.seat_records import invite_seat_fields
    from mobe.core.domain.cells.kinds.org.network.join.seats import (
        OrgInviteSeatBinding,
        OrgInviteSeatRejected,
        OrgInviteSeats,
    )
    from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime

    def open_runtime():
        return OrgFsRuntime(tmp_path / "orgfs", node_id="isolated-owner", author=OWNER)

    runtime = open_runtime()
    try:
        fs = runtime.facade
        directory = fs.create_space("group-root").space_id
        acl = fs.create_space("group-root-acl").space_id
        store = OrgFsDirectoryStore(fs)
        store.ensure_org_directory_roots("group-root")
        binding = OrgInviteSeatBinding("group-root", directory, acl, None, "authority-device", OWNER, ISSUER)
        invite = OrgInviteSeats("a" * 64, binding, NOW + 60)
        note = {"org": invite.binding.org, "user": "Display only", "tokenDigest": invite.invite_id,
                "expiresAt": datetime.fromtimestamp(invite.expires_at, timezone.utc).isoformat()}
        store.put_invite(binding.org, invite.invite_id, {**note, **invite_seat_fields(invite)})
        store.put_invite(binding.org, "b" * 64, {**note, "tokenDigest": "b" * 64})
        records = OrgFsInviteSeatRecords(fs, binding)
        assert records.list_invitations() == (invite,)
        original = fs.invite_if_member_row

        def interrupt(space_id, user, mode, **kwargs):
            if space_id == directory and failure == "before-directory":
                raise OSError("injected interruption")
            row = original(space_id, user, mode, **kwargs)
            if (space_id, failure) in ((acl, "after-acl"), (directory, "after-directory")):
                raise OSError("injected interruption")
            return row

        with monkeypatch.context() as patch:
            patch.setattr(fs, "invite_if_member_row", interrupt)
            with pytest.raises(OSError, match="injected interruption"):
                _redeem((records, fs, invite))
        runtime.close()
        runtime = open_runtime()
        fs = runtime.facade
        recovered = OrgFsInviteSeatRecords(fs, binding)
        assert recovered.list_invitations()[0].redemption.uid == UID
        assert any(row.principal == PRINCIPAL and row.mode == "ro" for row in fs.read_space_members(acl).rows)
        before = {row.principal for row in fs.read_space_members(directory).rows}
        assert (PRINCIPAL in before) == (failure == "after-directory")
        committed = _redeem((recovered, fs, invite))
        assert committed.space_id == directory
        assert committed.row in fs.read_space_members(directory).rows
        path = f"directory/invites/{invite.invite_id}.json"
        saved = json.loads(fs.read_text(directory, path)[0])
        assert {key: saved[key] for key in note} == note
        assert saved["redemption"]["uid"] == UID

        other = replace(invite, invite_id="c" * 64)
        other_note = {**note, "tokenDigest": other.invite_id}
        reopened_store = OrgFsDirectoryStore(fs)
        reopened_store.put_invite(binding.org, other.invite_id, {**other_note, **invite_seat_fields(other)})
        with pytest.raises(OrgInviteSeatRejected):
            _redeem((recovered, fs, other))
        other_saved = next(item for item in recovered.list_invitations() if item.invite_id == other.invite_id)
        assert other_saved.redemption is None

        reopened_store.put_invite(binding.org, other.invite_id, {**saved, **other_note})
        for conflicting in (invite, other):
            with pytest.raises(OrgInviteSeatRejected):
                _redeem((recovered, fs, conflicting))
        assert committed.row in fs.read_space_members(directory).rows
        fs.remove(directory, f"directory/invites/{other.invite_id}.json")
        fs.remove_member(directory, PRINCIPAL)
        with pytest.raises(OrgInviteSeatRejected):
            _redeem((recovered, fs, invite))
        assert all(row.principal != PRINCIPAL or row.removed_at for row in fs.read_space_members(directory).rows)
    finally:
        runtime.close()
