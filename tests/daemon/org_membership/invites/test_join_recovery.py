"""A committed Tailnet join can precede the two replicated OrgFS seats."""

from dataclasses import replace

import pytest

from mobe.identity import decode_invite, encode_invite
from mobe.kernel import DaemonRequestError

from .test_join_late_bodies import (
    INVITEE,
    ORG,
    InviteeNode,
    _service,
    isolated_environment as isolated_environment,
    owner_org as owner_org,
)


@pytest.mark.parametrize("resume", [False, True])
def test_join_waits_for_seats_without_redeeming_again(tmp_path, owner_org, resume):
    owner_org.membership._fixture_grants.clear()
    invitee = InviteeNode(tmp_path, owner_org, join_timeout_seconds=0.0)
    authority = owner_org.runtime.facade
    local = invitee.runtime.facade
    directory, acl = owner_org.directory_id, owner_org.acl_id
    user = f"user:{INVITEE}"
    grants = [(directory, "rw"), (acl, "ro")]
    waits = []

    def release_seat(seconds):
        waits.append(seconds)
        assert grants, "unexpected retry after both seats were granted"
        space, mode = grants.pop(0)
        authority.invite(space, user, mode)

    try:
        if resume:
            grants.pop(0)
            authority.invite(directory, user, "rw")
            with pytest.raises(DaemonRequestError) as missing:
                invitee.join()
            assert missing.value.code == "not-a-member"
            assert missing.value.data["spaceId"] == acl
            assert {space.space_id for space in local.spaces()} == {directory}
            original = local.members(directory)
            assert invitee.own_device_rows() == []

        invitee.service = _service(
            invitee.runtime, invitee.home, invitee.membership, sleep=release_seat
        )
        join_space = invitee.service._join_with_retry
        spaces = []

        def wait_for_seat(space_id, *, await_reconciliation):
            assert await_reconciliation
            spaces.append(space_id)
            join_space(space_id, await_reconciliation=True)

        invitee.service._join_with_retry = wait_for_seat
        if resume:
            altered = replace(decode_invite(owner_org.link), acl_space_id="other-acl")
            with pytest.raises(DaemonRequestError) as mismatch:
                invitee.join(link=encode_invite(altered))
            assert mismatch.value.code == "INVITE_CONSUMED"
            assert waits == []

        assert invitee.join()["org"] == ORG
        assert spaces == ([acl] if resume else [directory, acl])
        assert waits == ([0.5] if resume else [0.5, 0.5])
        assert grants == []
        if resume:
            assert local.members(directory) == original
        for space, mode in [(directory, "rw"), (acl, "ro")]:
            assert [row.mode for row in local.members(space) if row.user == user] == [mode]
        assert invitee.own_device_rows() == [invitee.node]
        with pytest.raises(DaemonRequestError) as replay:
            invitee.join()
        assert replay.value.code == "INVITE_CONSUMED"
        assert [op for op, _ in invitee.membership.calls].count("invite-redeem") == 1
    finally:
        invitee.close()
