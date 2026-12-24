"""Deterministic rejoin-waits-for-seat, refusal-limit, and removed-member control tests."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.actors import ActorHostRegistry
from mobe.core.domain.cells.kinds.org.cell_actor.actor import (
    JOIN_CALL_TIMEOUT_S,
    OrgCellActor,
)
from mobe.core.domain.cells.kinds.org.network import service as org_service_module
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.domain.cells.kinds.org.network.tailnet import budget as org_budget_module
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import SyncRequest, decode_reply
from mobe.identity import decode_invite
from mobe.kernel import DaemonRequestError, MEMBERSHIP_BUDGETS, ipc_errors
from tests.support.tailnet_membership import FakeMembershipSidecar, confirm_removal, member

from .test_join_late_bodies import (
    INVITEE,
    ORG,
    InviteeNode,
    _service,
    isolated_environment as isolated_environment,
    owner_org as owner_org,
)


def _allow_rejoin_after_tombstone(membership: FakeMembershipSidecar) -> None:
    """Permit a fresh device of a previously tombstoned owner to redeem a new invite."""
    original = membership._invite_redeem

    def patched(params):
        invite = params["invite"]
        table = membership.tailnets.get(invite.get("tailnetId"))
        if table is not None and not membership._closed(table):
            stored = table["invites"].get(invite.get("inviteId"))
            if (
                stored is not None
                and stored["invite"] == invite
                and not stored.get("deviceId")
                and stored["spaceId"] == invite["tailnetId"]
            ):
                prior = table["members"].get(membership.local["deviceId"])
                active_same_owner = any(
                    row["owner"] == membership.local["owner"] and row["state"] == "active"
                    for row in table["members"].values()
                )
                if prior is None and not active_same_owner:
                    tombstones = {
                        dev: row
                        for dev, row in list(table["members"].items())
                        if row["owner"] == membership.local["owner"] and row["state"] in ("tombstone", "revoked")
                    }
                    for dev in tombstones:
                        del table["members"][dev]
                    try:
                        return original(params)
                    finally:
                        table["members"].update(tombstones)
        return original(params)

    membership._invite_redeem = patched


def _fake_time(monkeypatch, clock: list[float]) -> None:
    timer = SimpleNamespace(monotonic=lambda: clock[0])
    for module in (org_service_module, org_budget_module):
        monkeypatch.setattr(module, "time", timer)


def test_rejoin_after_leave_waits_for_seat_and_succeeds(tmp_path, owner_org):
    """Former member who left gets a new invitation on a fresh home; seat arrives after first sync."""
    owner_org.membership._fixture_grants.clear()
    authority = owner_org.runtime.facade
    directory, acl = owner_org.directory_id, owner_org.acl_id
    user = f"user:{INVITEE}"

    authority.invite(directory, user, "rw")
    authority.invite(acl, user, "ro")
    authority.remove_member(acl, user)
    authority.remove_member(directory, user)
    assert user in authority._existing_space(directory).removed_members

    old_dev = member(INVITEE, "node-left-old")
    old_dev["state"] = "tombstone"
    old_dev["address"] = ""
    owner_org.membership.tailnets[directory]["members"]["node-left-old"] = old_dev

    invitee = InviteeNode(tmp_path, owner_org, join_timeout_seconds=30.0)
    _allow_rejoin_after_tombstone(invitee.membership)
    waits: list[float] = []
    grants = [(directory, "rw"), (acl, "ro")]

    def grant_on_retry(seconds: float) -> None:
        waits.append(seconds)
        if grants:
            space, mode = grants.pop(0)
            authority.invite(space, user, mode)

    try:
        invitee.service = _service(
            invitee.runtime, invitee.home, invitee.membership, sleep=grant_on_retry
        )
        result = invitee.join()
        assert result["org"] == ORG
        assert waits == [0.5, 0.5]
        assert grants == []
        for space, mode in ((directory, "rw"), (acl, "ro")):
            assert [m.mode for m in authority.members(space) if m.user == user] == [mode]
            assert [m.mode for m in invitee.runtime.facade.members(space) if m.user == user] == [mode]
    finally:
        invitee.close()


def test_rejoin_after_owner_removal_waits_for_seat_and_succeeds(tmp_path, owner_org):
    """Former member removed by owner gets a new invitation on a fresh home; seat arrives after first sync."""
    authority = owner_org.runtime.facade
    directory, acl = owner_org.directory_id, owner_org.acl_id
    user = f"user:{INVITEE}"

    first_home = InviteeNode(tmp_path / "first", owner_org, node="node-first", join_timeout_seconds=30.0)
    try:
        assert first_home.join()["org"] == ORG
    finally:
        first_home.close()

    removal = confirm_removal(owner_org.service.remove, ORG, INVITEE)
    assert removal["phase"] == "complete"
    assert user not in {m.user for m in authority.members(directory)}
    assert user in authority._existing_space(directory).removed_members

    owner_org.membership._fixture_grants.clear()
    fresh_link = owner_org.service.invite(ORG)["link"]
    fresh_home = InviteeNode(tmp_path / "fresh", owner_org, node="node-fresh", join_timeout_seconds=30.0)
    _allow_rejoin_after_tombstone(fresh_home.membership)
    waits: list[float] = []
    grants = [(directory, "rw"), (acl, "ro")]

    def grant_on_retry(seconds: float) -> None:
        waits.append(seconds)
        if grants:
            space, mode = grants.pop(0)
            authority.invite(space, user, mode)

    try:
        fresh_home.service = _service(
            fresh_home.runtime, fresh_home.home, fresh_home.membership, sleep=grant_on_retry
        )
        result = fresh_home.join(link=fresh_link)
        assert result["org"] == ORG
        assert waits == [0.5, 0.5]
        assert grants == []
        for space, mode in ((directory, "rw"), (acl, "ro")):
            assert [m.mode for m in authority.members(space) if m.user == user] == [mode]
            assert [m.mode for m in fresh_home.runtime.facade.members(space) if m.user == user] == [mode]
    finally:
        fresh_home.close()


def test_rejoin_truly_no_seat_times_out_at_limit_and_leaves_home_unusable(
    monkeypatch, tmp_path, owner_org
):
    """Withdrawn/missing seat retries until the 30 s limit (fake clock), fails not-a-member/not-invited,
    and leaves the fresh home unable to reuse the same link, a new link, or recover after restart."""
    owner_org.membership._fixture_grants.clear()
    authority = owner_org.runtime.facade
    directory, acl = owner_org.directory_id, owner_org.acl_id
    user = f"user:{INVITEE}"

    authority.invite(directory, user, "rw")
    authority.invite(acl, user, "ro")
    authority.remove_member(acl, user)
    authority.remove_member(directory, user)

    old_dev = member(INVITEE, "node-withdrawn-old")
    old_dev["state"] = "tombstone"
    old_dev["address"] = ""
    owner_org.membership.tailnets[directory]["members"]["node-withdrawn-old"] = old_dev

    clock = [1000.0]
    waits: list[float] = []

    def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        clock[0] += seconds

    _fake_time(monkeypatch, clock)
    invitee = InviteeNode(tmp_path, owner_org, join_timeout_seconds=30.0)
    _allow_rejoin_after_tombstone(invitee.membership)

    try:
        invitee.service = _service(
            invitee.runtime, invitee.home, invitee.membership, sleep=fake_sleep
        )
        with pytest.raises(DaemonRequestError) as caught:
            invitee.join()
        assert caught.value.code == "not-a-member"
        assert caught.value.data["reason"] == "not-invited"
        assert caught.value.data["spaceId"] == directory
        assert sum(waits) == pytest.approx(30.0)
        assert invitee.runtime.facade.spaces() == ()
        assert invitee.service.list()["orgs"] == []

        parsed = decode_invite(owner_org.link)
        token_id = hashlib.sha256(parsed.token.encode("utf-8")).hexdigest()
        consumed = json.loads((invitee.home / "org" / "join-consumed.json").read_text(encoding="utf-8"))
        assert token_id in consumed
        assert not (invitee.home / "org" / "join-attempts" / f"{token_id}.json").exists()

        authority.invite(directory, user, "rw")
        authority.invite(acl, user, "ro")

        with pytest.raises(DaemonRequestError) as same_err:
            invitee.join(link=owner_org.link)
        assert same_err.value.code == "INVITE_CONSUMED"

        new_link = owner_org.service.invite(ORG)["link"]
        with pytest.raises(DaemonRequestError) as new_err:
            invitee.join(link=new_link)
        assert new_err.value.code == "MEMBER_CONFLICT"

        store_dir = tmp_path / f"{invitee.node}-state"
        invitee_home = invitee.home
        invitee_membership = invitee.membership
        invitee_node = invitee.node
    finally:
        invitee.close()

    restarted_hosts = ActorHostRegistry()
    restarted_runtime = OrgFsRuntime(
        store_dir,
        author=user,
        node_id=invitee_node,
        actor_host=restarted_hosts.host_for("orgfs"),
    )
    try:
        restarted_service = _service(
            restarted_runtime, invitee_home, invitee_membership, sleep=fake_sleep
        )
        assert restarted_runtime.facade.spaces() == ()
        assert restarted_service.list()["orgs"] == []
    finally:
        restarted_runtime.close()
        restarted_hosts.shutdown(5.0)


def test_control_removed_member_without_new_invitation_cannot_enter(tmp_path, owner_org):
    """Condition D control: removed member without a new invitation (or with old used link)
    cannot get in, gains no seat, and syncs no org content."""
    authority = owner_org.runtime.facade
    directory, acl = owner_org.directory_id, owner_org.acl_id
    user = f"user:{INVITEE}"
    authority.write_text(directory, "secret-note.txt", "members only")

    old_home = InviteeNode(tmp_path / "old", owner_org, node="node-old", join_timeout_seconds=30.0)
    try:
        assert old_home.join()["org"] == ORG
    finally:
        old_home.close()

    removal = confirm_removal(owner_org.service.remove, ORG, INVITEE)
    assert removal["phase"] == "complete"
    assert user not in {m.user for m in authority.members(directory)}
    assert user not in {m.user for m in authority.members(acl)}

    intruder = InviteeNode(tmp_path / "intruder", owner_org, node="node-intruder", join_timeout_seconds=30.0)
    try:
        with pytest.raises(OrgFsError) as direct_err:
            intruder.service._join_with_retry(directory, await_reconciliation=False)
        assert direct_err.value.code == "not-a-member"

        with pytest.raises(DaemonRequestError) as old_link_err:
            intruder.join(link=owner_org.link)
        assert old_link_err.value.code == "INVITE_CONSUMED"

        owner_mesh = owner_org.runtime._mesh(directory)
        assert owner_mesh is not None
        reply = decode_reply(
            owner_mesh.serve_sync(
                SyncRequest(
                    space_id=directory,
                    round="control-1",
                    requester_node=intruder.node,
                    requester_author=user,
                    vectors=(("meta", b"\x00"), ("tree", b"\x00"), ("secret-note.txt", b"\x00")),
                    max_bytes=1024 * 1024,
                )
            ),
            space_id=directory,
            round="control-1",
            supplier="node-owner",
            requested={"meta", "tree", "secret-note.txt"},
        )
        assert reply.entries
        assert {entry.doc_id for entry in reply.entries} == {"meta"}
        assert b"members only" not in b"".join(entry.update or b"" for entry in reply.entries)

        assert intruder.runtime.facade.spaces() == ()
        assert user not in {m.user for m in authority.members(directory)}
        assert user not in {m.user for m in authority.members(acl)}
        with pytest.raises(OrgFsError) as read_err:
            intruder.runtime.facade.read_text(directory, "secret-note.txt")
        assert read_err.value.code == "unknown-space"
    finally:
        intruder.close()


def test_org_cell_actor_join_waits_past_default_call_timeout_for_not_invited(
    monkeypatch, tmp_path, owner_org
):
    """Real OrgCellActor waits past call_timeout_s for org_join and returns not-a-member/not-invited,
    while non-join commands still time out with ORG_ACTOR_TIMEOUT at call_timeout_s."""
    assert MEMBERSHIP_BUDGETS["join"].seconds < JOIN_CALL_TIMEOUT_S < MEMBERSHIP_BUDGETS["join-cli"].seconds

    owner_org.membership._fixture_grants.clear()
    authority = owner_org.runtime.facade
    directory, acl = owner_org.directory_id, owner_org.acl_id
    user = f"user:{INVITEE}"

    authority.invite(directory, user, "rw")
    authority.invite(acl, user, "ro")
    authority.remove_member(acl, user)
    authority.remove_member(directory, user)

    old_dev = member(INVITEE, "node-actor-timeout-old")
    old_dev["state"] = "tombstone"
    old_dev["address"] = ""
    owner_org.membership.tailnets[directory]["members"]["node-actor-timeout-old"] = old_dev

    invitee = InviteeNode(tmp_path, owner_org, node="node-actor-join", join_timeout_seconds=1.0)
    _allow_rejoin_after_tombstone(invitee.membership)
    monkeypatch.setattr(org_service_module, "JOIN_RETRY_SECONDS", 0.05)
    invitee.service = _service(
        invitee.runtime,
        invitee.home,
        invitee.membership,
        join_timeout_seconds=1.0,
        sleep=time.sleep,
    )
    actor = OrgCellActor(
        org=ORG,
        app=invitee.app,
        service_factory=lambda: invitee.service,
        actor_host=invitee.actor_hosts.host_for("org-cell"),
        call_timeout_s=0.05,
        join_call_timeout_s=15.0,
    )
    release_other = threading.Event()
    try:
        assert actor._cell is not None
        with pytest.raises(OrgFsError) as join_err:
            actor.org_join(owner_org.link)
        assert join_err.value.code == "not-a-member"
        assert join_err.value.details.get("reason") == "not-invited"

        def slow_invite(_org: str) -> dict[str, str]:
            release_other.wait(0.25)
            return {}

        monkeypatch.setattr(invitee.service, "invite", slow_invite)
        with pytest.raises(OrgNetworkError) as other_err:
            actor.org_invite()
        assert other_err.value.code == ipc_errors.ORG_ACTOR_TIMEOUT
        assert other_err.value.details.get("timeoutSeconds") == 0.05
    finally:
        release_other.set()
        actor.close()
        invitee.close()


def test_rejoin_acl_timeout_resumes_and_succeeds_with_same_link_and_home(
    monkeypatch, tmp_path, owner_org
):
    """Directory seat succeeds while ACL seat times out: retrying the SAME link in the SAME home resumes and succeeds."""
    owner_org.membership._fixture_grants.clear()
    authority = owner_org.runtime.facade
    directory, acl = owner_org.directory_id, owner_org.acl_id
    user = f"user:{INVITEE}"

    authority.invite(directory, user, "rw")
    authority.invite(acl, user, "ro")
    authority.remove_member(acl, user)
    authority.remove_member(directory, user)

    old_dev = member(INVITEE, "node-acl-resume-old")
    old_dev["state"] = "tombstone"
    old_dev["address"] = ""
    owner_org.membership.tailnets[directory]["members"]["node-acl-resume-old"] = old_dev

    authority.invite(directory, user, "rw")

    clock = [2000.0]
    waits: list[float] = []

    def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        clock[0] += seconds

    _fake_time(monkeypatch, clock)
    invitee = InviteeNode(tmp_path, owner_org, node="node-acl-resume", join_timeout_seconds=30.0)
    _allow_rejoin_after_tombstone(invitee.membership)
    try:
        invitee.service = _service(
            invitee.runtime, invitee.home, invitee.membership, sleep=fake_sleep
        )
        with pytest.raises(DaemonRequestError) as caught:
            invitee.join()
        assert caught.value.code == "not-a-member"
        assert caught.value.data["reason"] == "not-invited"
        assert caught.value.data["spaceId"] == acl
        assert sum(waits) == pytest.approx(30.0)

        parsed = decode_invite(owner_org.link)
        token_id = hashlib.sha256(parsed.token.encode("utf-8")).hexdigest()
        attempt_file = invitee.home / "org" / "join-attempts" / f"{token_id}.json"
        assert attempt_file.exists()

        authority.invite(acl, user, "ro")
        waits.clear()
        resumed = invitee.join()
        assert resumed["org"] == ORG
        assert not attempt_file.exists()
        for space, mode in ((directory, "rw"), (acl, "ro")):
            assert [m.mode for m in invitee.runtime.facade.members(space) if m.user == user] == [mode]
    finally:
        invitee.close()


def test_rejoin_waits_out_cleanup_reported_by_the_real_lifecycle(monkeypatch, tmp_path, owner_org):
    """The cleanup mark crosses the real lifecycle worker and the join keeps waiting for the seat."""
    owner_org.membership._fixture_grants.clear()
    authority = owner_org.runtime.facade
    directory, acl = owner_org.directory_id, owner_org.acl_id
    user = f"user:{INVITEE}"
    authority.invite(directory, user, "rw")
    authority.invite(acl, user, "ro")
    authority.remove_member(acl, user)
    authority.remove_member(directory, user)

    old_dev = member(INVITEE, "node-cleanup-old")
    old_dev["state"] = "tombstone"
    old_dev["address"] = ""
    owner_org.membership.tailnets[directory]["members"]["node-cleanup-old"] = old_dev

    _fake_time(monkeypatch, clock := [3000.0])
    waits: list[float] = []
    cleaning = threading.Event()
    reported: list[str] = []
    invitee = InviteeNode(tmp_path, owner_org, node="node-cleanup", join_timeout_seconds=30.0)
    _allow_rejoin_after_tombstone(invitee.membership)
    facade = invitee.runtime.facade
    pending, awaited = facade._has_pending_abandon, facade._await_abandon_join

    def still_cleaning(space_id: str) -> bool:
        if cleaning.is_set():
            reported.append(space_id)
            return True
        return pending(space_id)

    def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        clock[0] += seconds
        if len(waits) == 1:
            cleaning.set()
        if len(waits) == 3:
            cleaning.clear()
            authority.invite(directory, user, "rw")
            authority.invite(acl, user, "ro")

    monkeypatch.setattr(facade, "_has_pending_abandon", still_cleaning)

    def still_waiting(*args, **kwargs) -> bool:
        return False if cleaning.is_set() else awaited(*args, **kwargs)

    monkeypatch.setattr(facade, "_await_abandon_join", still_waiting)
    try:
        invitee.service = _service(invitee.runtime, invitee.home, invitee.membership, sleep=fake_sleep)
        assert invitee.join()["org"] == ORG
        assert waits == [0.5, 0.5, 0.5]
        assert reported
    finally:
        cleaning.clear()
        invitee.close()


def test_rejoin_resumes_after_the_seat_limit_cuts_a_blocked_acl_attempt(monkeypatch, tmp_path, owner_org):
    """An ACL attempt cut by the seat limit is discarded, so the same link and home resume."""
    owner_org.membership._fixture_grants.clear()
    authority = owner_org.runtime.facade
    directory, acl = owner_org.directory_id, owner_org.acl_id
    user = f"user:{INVITEE}"
    authority.invite(directory, user, "rw")
    authority.invite(acl, user, "ro")
    authority.remove_member(acl, user)
    authority.remove_member(directory, user)

    old_dev = member(INVITEE, "node-acl-cut-old")
    old_dev["state"] = "tombstone"
    old_dev["address"] = ""
    owner_org.membership.tailnets[directory]["members"]["node-acl-cut-old"] = old_dev

    _fake_time(monkeypatch, clock := [4000.0])
    invitee = InviteeNode(tmp_path, owner_org, node="node-acl-cut", join_timeout_seconds=30.0)
    _allow_rejoin_after_tombstone(invitee.membership)
    facade = invitee.runtime.facade
    fill, real_join = invitee.runtime._fill_joined_space, facade.join
    release = threading.Event()

    def fake_sleep(seconds: float) -> None:
        clock[0] += seconds
        authority.invite(directory, user, "rw")
        authority.invite(acl, user, "ro")

    def join_then_age(space_id: str, **kwargs):
        info = real_join(space_id, **kwargs)
        if space_id == directory:
            clock[0] = 4029.8
        return info

    def blocked_fill(space_id: str, holders):
        if space_id == acl:
            assert release.wait(10.0)
        return fill(space_id, holders)

    monkeypatch.setattr(facade, "join", join_then_age)
    monkeypatch.setattr(invitee.runtime, "_fill_joined_space", blocked_fill)
    try:
        invitee.service = _service(invitee.runtime, invitee.home, invitee.membership, sleep=fake_sleep)
        with pytest.raises(DaemonRequestError) as caught:
            invitee.join()
        assert caught.value.code == "unavailable"
        assert caught.value.data["leg"] == "join-orgfs"
        assert caught.value.data.get("reason") != "not-invited"
        token_id = hashlib.sha256(decode_invite(owner_org.link).token.encode("utf-8")).hexdigest()
        attempt_file = invitee.home / "org" / "join-attempts" / f"{token_id}.json"
        assert attempt_file.exists()

        release.set()
        deadline = time.monotonic() + 5.0
        while (invitee.runtime._spaces_root / acl).exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not (invitee.runtime._spaces_root / acl).exists()

        assert invitee.join()["org"] == ORG
        assert not attempt_file.exists()
        for space, mode in ((directory, "rw"), (acl, "ro")):
            assert [m.mode for m in facade.members(space) if m.user == user] == [mode]
    finally:
        release.set()
        invitee.close()
