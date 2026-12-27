# Decisions (#2837, coordinator ruling t1rd, 2026-12-24):
# - The rig of ``test_roster_device_check`` holds the root organization.  A
#   sub-organization uses the network of the root, as its document says.
# - The order in which holders are asked is fixed, so the device under test is
#   always asked first unless the check leaves it out.
# - A holder that is refused does not end the join: the next one is asked, and
#   the last check then decides about every device that answered.
# - A finished join schedules one more pull from the same holder by the resident
#   sync.  ``asked`` lists every pull, ``by_join`` only those of the join, so an
#   exact order is compared with ``by_join``.
# - Control: the same join asks that device while the roster lists it active.
"""Joining a space of an organization checks devices against the roster of that organization."""

from __future__ import annotations

from copy import deepcopy
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.messaging.orgfs_binding import OrganizationUnread, space_tailnet
from mobe.core.app.application.messaging.orgfs_binding import TailnetDeviceOwners
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.join import JoinAttempt
from mobe.core.domain.cells.kinds.org.network.service import DEFAULT_JOIN_TIMEOUT_SECONDS, OrgNetworkService
from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import sync as state_sync
from mobe.core.edge.adapters.storage.replicated_spaces.sync import SyncError
from mobe.core.edge.adapters.storage.replicated_spaces.sync.interface import SyncInterrupted

from ..support import Peers, eventually
from ..removal.test_roster_device_check import A1, ALICE, B1, B2, BOB, Rig, _require, _tailnet

JOINER = "node-c1"


class SubOrg:
    def __init__(self, peers: Peers, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rig, self.peers, self.asked = Rig(peers), peers, []
        self.by_join: list[str] = []
        a1, b2 = self.rig.a1, self.rig.b2
        self.directory = str(uuid4())
        Rig.found(a1, self.directory)
        OrgFsDirectoryStore(a1.fs).put_org_meta(f"group-{self.directory}", {
            "state": "active", "parent": f"group-{self.rig.space}",
            "parentSpaceId": self.rig.space, "tailnetId": self.rig.space,
        })
        self.acl = a1.fs.create_space(f"group-{self.directory}-acl").space_id
        a1.fs.update_space_meta(self.directory, {"aclSpaceId": self.acl})
        for space in (self.directory, self.acl):
            a1.fs.invite(space, BOB, "rw")
            a1.sync(space)
            b2.fs.join(space)
        self.rig.write(a1, "kept", self.directory)
        rounds, pull = state_sync.HolderRounds, state_sync.StateSpaceSync.sync_from

        def sync_from(sync, supplier, **limits):
            if sync.node_id == JOINER:
                self.asked.append(supplier)
                if not sync._asks_by_itself:  # noqa: SLF001 - the temporary sync of a join
                    self.by_join.append(supplier)
            return pull(sync, supplier, **limits)

        monkeypatch.setattr(state_sync, "HolderRounds", lambda _holders, *rest: rounds([B2, A1], *rest))
        monkeypatch.setattr(state_sync.StateSpaceSync, "sync_from", sync_from)

    def joiner(self):
        peer = self.peers.add(JOINER, ALICE)
        self.rig.rosters[JOINER] = [deepcopy(self.rig.rosters[A1][0])]
        self.rig.bind(peer)
        return peer

    def service(self, peer, home) -> OrgNetworkService:
        service = object.__new__(OrgNetworkService)
        service._fs, service._home, service._sleep = peer.fs, home, time.sleep
        service._join_budget, service._join_timeout_seconds = JoinBudget(), DEFAULT_JOIN_TIMEOUT_SECONDS
        service._own_member_added_at = lambda _space: "2026-12-25T00:00:00Z"
        return service

    def spaces(self, peer) -> set[str]:
        return {space.space_id for space in peer.fs.spaces()}


@pytest.fixture
def sub(peers: Peers, monkeypatch: pytest.MonkeyPatch) -> SubOrg:
    return SubOrg(peers, monkeypatch)


@pytest.mark.parametrize("state, first", [("tombstone", A1), ("active", B2)])
def test_a_sub_organization_is_joined_by_the_roster_of_its_network(sub: SubOrg, state: str, first: str) -> None:
    sub.rig.mark(state, A1, B1)
    peer = sub.joiner()

    for space in (sub.directory, sub.acl):
        sub.asked.clear()
        peer.fs.join(space, tailnet_id=sub.rig.space)
        assert sub.asked[0] == first
        assert (B2 in sub.asked) is (state == "active")

    assert sub.spaces(peer) == {sub.directory, sub.acl}
    eventually(lambda: _require(f"kept-{A1}.md" in sub.rig.names(peer, sub.directory)))


def test_an_acl_space_alone_is_not_joined_by_its_id(sub: SubOrg) -> None:
    peer = sub.joiner()

    with pytest.raises(OrgFsError) as refused:
        peer.fs.join(sub.rig.acl)

    assert (refused.value.code, refused.value.details["reason"]) == ("invalid-argument", "org-join-required")
    assert sub.spaces(peer) == set()
    assert not (peer.runtime._spaces_root / sub.rig.acl).exists()  # noqa: SLF001 - nothing stays on disk
    for space in (sub.rig.space, sub.rig.acl):
        peer.fs.join(space)
    assert sub.spaces(peer) == {sub.rig.space, sub.rig.acl}


@pytest.mark.parametrize("state", ["tombstone", "active"])
def test_a_directory_joined_by_its_id_alone_is_checked_against_every_known_roster(sub: SubOrg, state: str) -> None:
    sub.rig.mark(state, A1, B1)
    peer = sub.joiner()

    if state == "active":
        peer.fs.join(sub.directory)
        assert sub.asked[0] == B2 and sub.spaces(peer) == {sub.directory}
        return
    with pytest.raises(OrgFsError) as refused:
        peer.fs.join(sub.directory)

    assert (refused.value.code, refused.value.details["reason"]) == ("invalid-argument", "org-join-required")
    assert sub.asked == [B2, A1] and sub.spaces(peer) == set()
    sub.asked.clear()
    sub.by_join.clear()
    peer.fs.join(sub.directory, tailnet_id=sub.rig.space)
    assert sub.by_join == [A1] and set(sub.asked) == {A1}
    assert sub.spaces(peer) == {sub.directory}


def test_a_device_removed_while_the_join_runs_ends_it(sub: SubOrg) -> None:
    peer, pull = sub.joiner(), state_sync.StateSpaceSync.sync_from

    def removed_after_it_answered(sync, supplier, **limits):
        result = pull(sync, supplier, **limits)
        for member in sub.rig.rosters[JOINER][0]["members"]:
            if member["deviceId"] == B2:
                member["state"] = "tombstone"
        return result

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(state_sync.StateSpaceSync, "sync_from", removed_after_it_answered)
        with pytest.raises(OrgFsError) as refused:
            peer.fs.join(sub.directory, tailnet_id=sub.rig.space)
    assert refused.value.code == "not-a-member"
    assert sub.spaces(peer) == set()

    peer.fs.join(sub.directory, tailnet_id=sub.rig.space)
    assert sub.spaces(peer) == {sub.directory}


def _remove_b2_once_it_answers(sub: SubOrg, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = state_sync.StateSpaceSync.sync_from

    def answered(sync, supplier, **limits):
        result = pull(sync, supplier, **limits)
        if sync.node_id == JOINER and supplier == B2:
            for member in sub.rig.rosters[JOINER][0]["members"]:
                if member["deviceId"] == B2:
                    member["state"] = "tombstone"
        return result

    monkeypatch.setattr(state_sync.StateSpaceSync, "sync_from", answered)


def test_an_invited_join_asks_the_other_devices_after_a_removal(sub: SubOrg, monkeypatch, tmp_path) -> None:
    peer = sub.joiner()
    _remove_b2_once_it_answers(sub, monkeypatch)

    sub.service(peer, tmp_path)._join_with_retry(sub.directory, await_reconciliation=True, tailnet_id=sub.rig.space)

    assert sub.asked.count(B2) == 1 and sub.asked[-1] == A1
    assert sub.spaces(peer) == {sub.directory}


def test_a_resumed_join_checks_the_network_the_invitation_names(sub: SubOrg, tmp_path) -> None:
    sub.rig.mark("tombstone", A1, B1)
    peer = sub.joiner()
    peer.fs.join(sub.directory, tailnet_id=sub.rig.space)
    peer.reopen()

    def unread(_space: str) -> str:
        raise OrganizationUnread(sub.directory, OrgFsError("unavailable", {}))

    peer.runtime.bind_device_owner_hint(TailnetDeviceOwners(
        lambda: {"tailnets": sub.rig.rosters[JOINER]}, ttl=0.0, tailnet_of=unread,
    ))
    link = SimpleNamespace(
        org=f"group-{sub.directory}", space_id=sub.directory, acl_space_id=sub.acl, tailnet={"tailnetId": sub.rig.space},
    )
    attempt = JoinAttempt(sub.service(peer, tmp_path), link, tmp_path / "attempt.json", "digest", resuming=True)
    attempt.path.write_text(json.dumps(attempt._partial_membership()))  # noqa: SLF001 - what the first try saved
    sub.asked.clear()

    attempt.join_spaces()

    assert set(sub.asked) == {A1}
    assert sub.spaces(peer) == {sub.directory, sub.acl}


def test_an_acl_space_follows_its_directory_at_once(sub: SubOrg) -> None:
    sub.rig.mark("tombstone", A1, B1)
    peer = sub.joiner()
    peer.runtime.bind_device_owner_hint(TailnetDeviceOwners(
        lambda: {"tailnets": sub.rig.rosters[JOINER]}, clock=lambda: 0.0,
        tailnet_of=lambda space: space_tailnet(peer.fs, space),
    ))
    with pytest.raises(OrgFsError) as refused:
        peer.fs.join(sub.rig.acl)
    assert refused.value.details["reason"] == "org-join-required" and B2 in sub.asked
    peer.fs.join(sub.rig.space)
    sub.asked.clear()

    peer.fs.join(sub.rig.acl)

    assert set(sub.asked) == {A1}
    assert sub.spaces(peer) == {sub.rig.space, sub.rig.acl}


def test_the_last_check_looks_the_organization_up_again() -> None:
    known = ["acl"]
    roster = {"tailnets": [{"tailnetId": "root", "memberReady": True, "members": [
        {"deviceId": A1, "owner": ALICE, "state": "active"}, {"deviceId": B2, "owner": BOB, "state": "tombstone"},
    ]}]}
    hint = TailnetDeviceOwners(lambda: roster, clock=lambda: 0.0, tailnet_of=lambda _space: known[0])
    assert hint.removed_devices("acl") == frozenset()
    known[0] = "root"
    assert hint.removed_devices("acl") == frozenset()

    assert hint.join_refusal("acl", f"group-{uuid4()}-acl", frozenset({A1})) is None
    assert hint.join_refusal("acl", f"group-{uuid4()}-acl", frozenset({B2})) == "supplier-not-member"


@pytest.mark.parametrize("error, listed", [
    (SyncError("busy", "busy"), True), (SyncError("unknown-space", "not held"), True),
    (SyncError("unavailable", "not ready"), True),
    (SyncError("not-a-member", "refused"), True), (SyncInterrupted("cut"), False),
])
def test_only_a_device_that_may_have_sent_content_counts(sub: SubOrg, monkeypatch, error, listed) -> None:
    sub.rig.mark("tombstone", A1, B1)
    peer, pull = sub.joiner(), state_sync.StateSpaceSync.sync_from

    def answer(sync, supplier, **limits):
        if sync.node_id == JOINER and supplier == B2:
            sub.asked.append(B2)
            raise error
        return pull(sync, supplier, **limits)

    monkeypatch.setattr(state_sync.StateSpaceSync, "sync_from", answer)
    if listed:
        peer.fs.join(sub.directory)
        assert sub.asked[:2] == [B2, A1] and sub.spaces(peer) == {sub.directory}
        return
    with pytest.raises(OrgFsError) as refused:
        peer.fs.join(sub.directory)
    assert refused.value.details["reason"] == "org-join-required"
    assert sub.spaces(peer) == set()


def test_a_removal_between_two_rounds_leaves_the_device_out_of_the_next(sub: SubOrg, monkeypatch) -> None:
    peer, pull, waiting = sub.joiner(), state_sync.StateSpaceSync.sync_from, [B2, A1]

    def not_ready_once(sync, supplier, **limits):
        if sync.node_id != JOINER or supplier not in waiting:
            return pull(sync, supplier, **limits)
        sub.by_join.append(supplier)
        waiting.remove(supplier)
        if supplier == B2:
            for member in sub.rig.rosters[JOINER][0]["members"]:
                if member["deviceId"] == B2:
                    member["state"] = "tombstone"
        raise SyncError("unavailable", "not ready")

    monkeypatch.setattr(state_sync.StateSpaceSync, "sync_from", not_ready_once)

    peer.fs.join(sub.directory, tailnet_id=sub.rig.space)

    assert sub.by_join == [B2, A1, A1] and set(sub.asked) == {A1}
    assert sub.spaces(peer) == {sub.directory}


def test_an_ordinary_space_is_joined_by_its_id_as_before(sub: SubOrg) -> None:
    sub.rig.mark("tombstone", A1, B1)
    peer = sub.joiner()
    sub.rig.rosters[JOINER].append(_tailnet(sub.rig.other, B1, B2))
    space = sub.rig.b2.fs.create_space("notes").space_id
    sub.rig.b2.fs.invite(space, ALICE, "rw")
    sub.rig.b2.sync(space)

    peer.fs.join(space)

    assert sub.by_join == [B2] and set(sub.asked) == {B2}
    assert sub.spaces(peer) == {space}


def test_the_named_network_counts_until_the_directory_tells_it() -> None:
    def tailnet_of(space: str) -> str:
        raise OrganizationUnread("directory", OrgFsError("unavailable", {}))

    roster = {"tailnets": [{"tailnetId": "root", "memberReady": True, "members": [
        {"deviceId": A1, "owner": ALICE, "state": "active"}, {"deviceId": B2, "owner": BOB, "state": "tombstone"},
    ]}]}
    hint = TailnetDeviceOwners(lambda: roster, clock=lambda: 0.0, tailnet_of=tailnet_of)
    assert hint.removed_devices("acl") == hint.removed_devices("directory") == frozenset()

    hint.place("directory", "root")

    assert hint.removed_devices("acl") == hint.removed_devices("directory") == {B2}


@pytest.mark.parametrize("tailnet, network", [
    ({"tailnetId": "root"}, {"tailnet_id": "root"}), ({"tailnetId": "directory"}, {}), (None, {}),
])
def test_an_invitation_names_only_an_inherited_network(tmp_path, tailnet, network) -> None:
    joined: list[tuple[str, dict]] = []
    service = SimpleNamespace(
        _fs=SimpleNamespace(spaces=tuple),
        _join_with_retry=lambda space, *, await_reconciliation, **named: joined.append((space, named)),
    )
    link = SimpleNamespace(space_id="directory", acl_space_id="acl", tailnet=tailnet)

    JoinAttempt(service, link, tmp_path / "attempt.json", "digest").join_spaces()

    assert joined == [("directory", network), ("acl", network)]
