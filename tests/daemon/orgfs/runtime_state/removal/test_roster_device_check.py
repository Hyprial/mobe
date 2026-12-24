# Decisions (t1rd ruling, 2026-12-24):
# - Three devices of two accounts, in two organizations.  The in-process
#   network keeps every node connected, so a case tests the roster check itself.
# - Each node reads its own rosters through the production hint.  A test
#   changes a roster the way the network layer does: a removal turns the row
#   into ``tombstone``, a rejoin turns it back into ``active``.
# - Control: in every case the same writes reach a device that stays.
# - A roster survives a restart in the network layer; the Go test
#   ``TestMemberKeepsTombstoneAcrossRestart`` proves that part.
# - The cases read the rosters without a cache.  Only the case of a new join
#   keeps the production cache and the real clock: a holder may refuse for as
#   long as it remembers the removal, and the retry of the org join outlasts it.
#   The device joins from an empty directory, as a user does after a removal.
"""A space of an organization checks devices against the roster of that organization."""

from __future__ import annotations

from copy import deepcopy
import json
from threading import Event, Thread
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.messaging.orgfs_binding import OrganizationUnread, space_tailnet
from mobe.core.app.application.messaging.orgfs_bridge import _TAILNET_OWNERS_TTL_S, TailnetDeviceOwners
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.service import DEFAULT_JOIN_TIMEOUT_SECONDS, OrgNetworkService
from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget
from mobe.core.domain.cells.kinds.org.org_directory.models import ORG_META_DOC
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import sync as state_sync
from mobe.core.edge.adapters.storage.replicated_spaces.sync import SyncError

from ..support import Peers, eventually, holds

ALICE, BOB = "user:alice@example", "user:bob@example"
A1, B1, B2 = "node-a1", "node-b1", "node-b2"


def _row(node: str, state: str = "active") -> dict[str, str]:
    return {"deviceId": node, "owner": ALICE if node == A1 else BOB, "state": state}


def _tailnet(tailnet: str, *nodes: str) -> dict[str, object]:
    return {"tailnetId": tailnet, "memberReady": True, "members": [_row(node) for node in nodes]}


class Rig:
    def __init__(self, peers: Peers) -> None:
        self.a1, self.b1, self.b2 = (peers.add(n, o) for n, o in ((A1, ALICE), (B1, BOB), (B2, BOB)))
        self.space, self.other = str(uuid4()), str(uuid4())
        both = [_tailnet(self.other, B1, B2)]
        self.rosters: dict[str, list[dict] | None] = {
            A1: [_tailnet(self.space, A1, B1, B2)],
            B1: [_tailnet(self.space, A1, B1, B2), *deepcopy(both)],
            B2: [_tailnet(self.space, A1, B1, B2), *deepcopy(both)],
        }
        for peer in (self.a1, self.b1, self.b2):
            self.bind(peer)
        self.found(self.a1, self.space)
        self.acl = self.a1.fs.create_space(f"group-{self.space}-acl").space_id
        self.a1.fs.update_space_meta(self.space, {"aclSpaceId": self.acl})
        self.found(self.b1, self.other)
        for host, spaces in ((self.a1, (self.space, self.acl)), (self.b1, (self.other,))):
            for space in spaces:
                if host is self.a1:
                    host.fs.invite(space, BOB, "rw")
                host.sync(space)
        for peer, spaces in ((self.b1, (self.space, self.acl)), (self.b2, (self.space, self.acl, self.other))):
            for space in spaces:
                peer.fs.join(space)
        for peer in (self.a1, self.b1, self.b2):
            self.write(peer, "before")
        eventually(lambda: self.same("before", self.a1, self.b1, self.b2))

    @staticmethod
    def found(host, space: str) -> None:
        host.fs.create_space(f"group-{space}", space_id=space)
        directory = OrgFsDirectoryStore(host.fs)
        directory.ensure_org_directory_roots(f"group-{space}")
        directory.put_org_meta(f"group-{space}", {"state": "active"})

    def bind(self, peer, *, ttl: float = 0.0) -> None:
        def status():
            rows = self.rosters[peer.node_id]
            if rows is None:
                raise TimeoutError("roster read timed out")
            return {"tailnets": rows}

        peer.runtime.bind_device_owner_hint(TailnetDeviceOwners(
            status, ttl=ttl, tailnet_of=lambda space: space_tailnet(peer.fs, space),
        ))

    def reopen(self, peer) -> None:
        peer.reopen()
        self.bind(peer)

    def mark(self, state: str, *nodes: str) -> None:
        for node in nodes:
            members = self.rosters[node][0]["members"]
            members[:] = [_row(row["deviceId"], state if row["deviceId"] == B2 else "active") for row in members]

    def write(self, peer, tag: str, space: str | None = None) -> None:
        peer.fs.write_text(space or self.space, f"{tag}-{peer.node_id}.md", tag)

    def names(self, peer, space: str | None = None) -> set[str]:
        return {node.name for node in peer.fs.listdir(space or self.space, "")}

    def text(self, peer, writer, tag: str) -> str:
        return peer.fs.read_text(self.space, f"{tag}-{writer.node_id}.md")[0]

    def same(self, tag: str, *peers) -> None:
        for reader in peers:
            for writer in peers:
                assert self.text(reader, writer, tag) == tag

    def absent(self, reader, tag: str, *writers) -> None:
        assert not self.names(reader) & {f"{tag}-{writer.node_id}.md" for writer in writers}

    def tick(self) -> None:
        for peer in (self.a1, self.b1, self.b2):
            for space in (self.space, self.acl):
                for supplier in (self.a1, self.b1, self.b2):
                    if supplier is not peer:
                        try:
                            peer.sync(space).sync_from(supplier.node_id)
                        except SyncError:
                            continue

    def split(self, tag: str) -> None:
        """Every device writes; the result follows the roster."""

        for peer in (self.a1, self.b1, self.b2):
            self.write(peer, tag)
        eventually(lambda: self.same(tag, self.a1, self.b1))
        self.tick()

        def check() -> None:
            self.absent(self.b2, tag, self.a1, self.b1)
            self.absent(self.a1, tag, self.b2)
            self.absent(self.b1, tag, self.b2)

        holds(check, duration=0.5)


@pytest.fixture
def rig(peers: Peers) -> Rig:
    return Rig(peers)


def test_a_space_follows_the_roster_of_its_own_organization(rig: Rig) -> None:
    rig.mark("tombstone", A1, B1)

    rig.split("removed")

    assert rig.text(rig.b2, rig.a1, "before") == "before"
    rig.write(rig.b1, "other", rig.other)
    eventually(lambda: _require("other-node-b1.md" in rig.names(rig.b2, rig.other)))


def _require(value: bool) -> None:
    assert value


def test_documents_and_blocks_follow_the_roster(rig: Rig) -> None:
    rig.mark("tombstone", A1, B1)
    digest = rig.b1.sync(rig.space).blob_store.put(rig.space, b"block", reason="ref")

    for space in (rig.space, rig.acl):
        with pytest.raises(SyncError) as pull:
            rig.b2.sync(space).sync_from(B1)
        assert pull.value.code == "not-a-member"
    with pytest.raises(SyncError) as block:
        rig.b2.sync(rig.space).fetch_blob(B1, digest)
    assert block.value.code == "not-a-member"


def test_a_closed_organization_serves_no_content_to_its_former_members(rig: Rig) -> None:
    digest = rig.a1.sync(rig.space).blob_store.put(rig.space, b"block", reason="ref")
    for rows in rig.rosters.values():
        rows[0].update(closed=True, members=[_row(node, "tombstone") for node in (A1, B1, B2)])
    rig.write(rig.a1, "closed")

    for space in (rig.space, rig.acl):
        for reader in (rig.b1, rig.b2):
            with pytest.raises(SyncError) as pull:
                reader.sync(space).sync_from(A1)
            assert pull.value.code == "not-a-member"
    with pytest.raises(SyncError) as block:
        rig.b1.sync(rig.space).fetch_blob(A1, digest)
    assert block.value.code == "not-a-member"
    holds(lambda: (rig.absent(rig.b1, "closed", rig.a1), rig.absent(rig.b2, "closed", rig.a1)), duration=0.5)
    rig.write(rig.b1, "other", rig.other)
    eventually(lambda: _require("other-node-b1.md" in rig.names(rig.b2, rig.other)))


def test_the_roster_applies_offline_and_across_restarts(rig: Rig) -> None:
    rig.b2.close()
    rig.mark("tombstone", A1, B1)
    rig.write(rig.a1, "offline")
    rig.b2.open()
    rig.bind(rig.b2)
    rig.tick()
    holds(lambda: rig.absent(rig.b2, "offline", rig.a1), duration=0.5)

    for peer in (rig.b1, rig.a1, rig.b2):
        rig.reopen(peer)
    rig.split("restarted")


def test_a_device_that_joins_again_catches_up_both_ways(rig: Rig) -> None:
    rig.mark("tombstone", A1, B1)
    rig.split("removed")

    rig.mark("active", A1, B1)

    def converged() -> None:
        rig.tick()
        rig.same("removed", rig.a1, rig.b1, rig.b2)

    eventually(converged)


def test_a_new_join_outlasts_the_remembered_removal(rig: Rig, peers: Peers) -> None:
    again, holders = peers.add("node-b3", BOB), (rig.a1, rig.b1, rig.b2)
    removed = {**_row(again.node_id), "state": "tombstone"}
    for holder in holders:
        rig.rosters[holder.node_id][0]["members"].append(dict(removed))
        rig.bind(holder, ttl=_TAILNET_OWNERS_TTL_S)
    rig.rosters[again.node_id] = [_tailnet(rig.space, A1, B1, B2, again.node_id)]
    rig.bind(again, ttl=_TAILNET_OWNERS_TTL_S)
    with pytest.raises(OrgFsError) as before:
        again.fs.join(rig.space)
    assert before.value.code == "not-a-member"
    for holder in holders:
        rig.rosters[holder.node_id][0]["members"][-1]["state"] = "active"
    refusals: list[tuple[str, object]] = []

    def join(space: str, **limits) -> None:
        try:
            again.fs.join(space, **limits)
        except OrgFsError as error:
            refusals.append((error.code, error.details.get("reason")))
            raise

    service = object.__new__(OrgNetworkService)
    service._fs = SimpleNamespace(join=join)
    service._sleep = time.sleep
    service._join_budget = JoinBudget()
    service._join_timeout_seconds = DEFAULT_JOIN_TIMEOUT_SECONDS

    for space in (rig.space, rig.acl):
        service._join_with_retry(space, await_reconciliation=True)

    assert refusals and set(refusals) == {("not-a-member", "not-a-member")}
    eventually(lambda: _require([rig.text(again, writer, "before") for writer in holders] == ["before"] * 3))
    rig.write(again, "after")
    eventually(lambda: _require([rig.text(holder, again, "after") for holder in holders] == ["after"] * 3))


@pytest.mark.parametrize("roster", ["missing-row", "expired-lease"])
def test_only_a_removal_refuses_a_device(rig: Rig, roster: str) -> None:
    for node in (A1, B1):
        row = rig.rosters[node][0]
        if roster == "missing-row":
            row["members"] = [item for item in row["members"] if item["deviceId"] != B2]
        else:
            row["memberReady"] = False
    rig.write(rig.b1, "kept")
    rig.write(rig.b2, "kept")

    def both() -> None:
        assert rig.text(rig.b2, rig.b1, "kept") == rig.text(rig.b1, rig.b2, "kept") == "kept"

    eventually(both)


def test_an_unreadable_roster_keeps_the_last_state(rig: Rig) -> None:
    rig.mark("tombstone", A1, B1)
    rig.split("removed")

    rig.rosters[B1] = None
    rig.write(rig.b1, "unreadable")

    rig.tick()
    holds(lambda: rig.absent(rig.b2, "unreadable", rig.b1), duration=0.5)


def test_an_update_can_carry_only_the_revision(
    rig: Rig, peers: Peers, monkeypatch,
) -> None:
    sync = rig.a1.sync(rig.space)
    frames: list[dict] = []
    put = sync.session.put

    def record(key, payload):
        frame = json.loads(payload)
        if frame.get("type") == "update":
            frames.append(frame)
        return put(key, payload)

    monkeypatch.setattr(sync.session, "put", record)

    def sent(tag: str) -> set[bool]:
        frames.clear()
        rig.write(rig.a1, tag)
        eventually(lambda: _require(rig.text(rig.b1, rig.a1, tag) == tag))
        assert frames
        return {"update" in frame for frame in frames}

    assert sent("whole") == {True}
    rig.mark("tombstone", A1, B1)
    assert sent("vectors") == {False}
    assert {frozenset(frame) for frame in frames} == {
        frozenset({"schemaVersion", "type", "spaceId", "node", "docId", "vector"}),
    }
    peers.disconnect(rig.b2)
    assert sent("whole-again") == {True}


def test_an_unresolved_space_keeps_the_last_known_organization() -> None:
    answers: list[object] = ["t-1", OrgFsError("unavailable", {})]
    events: list[str] = []

    def tailnet_of(_space: str) -> str:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return str(answer)

    status = SimpleNamespace(rows={"tailnets": [
        {"tailnetId": "t-1", "memberReady": True, "members": [_row(B2, "tombstone")]},
        {"tailnetId": "t-2", "memberReady": True, "members": [_row(B2)]},
    ]})
    hint = TailnetDeviceOwners(
        lambda: status.rows, ttl=0.0, tailnet_of=tailnet_of,
        log=lambda _level, event, **_fields: events.append(event),
    )

    assert hint.removed_devices("s") == {B2}
    assert hint.removed_devices("s") == {B2}
    assert events == ["orgfs.gate.space-tailnet-unresolved"]


def _hold_org_document(peer, monkeypatch) -> list[str]:
    """The directory is there, but the text of its org document has not arrived."""
    read, held = peer.fs.read_text, []

    def read_text(space_id, path, *rest, **options):
        if path == ORG_META_DOC:
            held.append(space_id)
            raise OrgFsError("unavailable", {})
        return read(space_id, path, *rest, **options)

    monkeypatch.setattr(peer.fs, "read_text", read_text)
    return held


def test_an_acl_space_is_checked_before_the_org_document_arrives(rig: Rig, monkeypatch) -> None:
    rig.mark("tombstone", A1, B1)
    held = _hold_org_document(rig.b1, monkeypatch)
    hint = TailnetDeviceOwners(
        lambda: {"tailnets": rig.rosters[B1]}, tailnet_of=lambda space: space_tailnet(rig.b1.fs, space),
    )
    assert hint.removed_devices(rig.acl) == hint.removed_devices(rig.space) == {B2}
    assert hint.removed_devices(rig.other) == frozenset()
    assert set(held) == {rig.space, rig.other}


def test_a_directory_found_later_replaces_the_space_itself() -> None:
    now, answers = [0.0], ["acl", OrganizationUnread("new", RuntimeError("no text yet"))]

    def tailnet_of(_space: str) -> str:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return str(answer)

    hint = TailnetDeviceOwners(lambda: _marked("new"), clock=lambda: now[0], tailnet_of=tailnet_of)
    assert hint.removed_devices("acl") == frozenset()
    now[0] = 5.0
    assert hint.removed_devices("acl") == {B2}


@pytest.mark.parametrize("org_document", ["there", "not-yet"])
def test_a_joining_device_follows_the_roster(
    rig: Rig, peers: Peers, monkeypatch, org_document: str,
) -> None:
    rounds = state_sync.HolderRounds
    asked: list[list[str]] = []

    def removed_first(holders, *rest):
        asked.append(sorted(holders, reverse=True))
        return rounds(asked[-1], *rest)

    monkeypatch.setattr(state_sync, "HolderRounds", removed_first)
    rig.mark("tombstone", A1, B1)
    for space in (rig.space, rig.acl):
        rig.write(rig.b2, "alone", space)
        rig.write(rig.a1, "kept", space)
        eventually(lambda space=space: _require(f"kept-{A1}.md" in rig.names(rig.b1, space)))
    joiner = peers.add("node-c1", ALICE)
    rig.rosters["node-c1"] = [deepcopy(rig.rosters[A1][0])]
    rig.bind(joiner)
    held = _hold_org_document(joiner, monkeypatch) if org_document == "not-yet" else None
    for space in (rig.space, rig.acl):
        joiner.fs.join(space)
        eventually(lambda space=space: _require(f"kept-{A1}.md" in rig.names(joiner, space)))
        assert f"alone-{B2}.md" not in rig.names(joiner, space)
    assert [order[0] for order in asked] == [B2, B2]
    assert held is None or rig.space in held


def test_finding_the_organization_may_ask_the_check_again() -> None:
    calls: list[str] = []

    def tailnet_of(space: str) -> str:
        calls.append(space)
        assert hint.removed_devices(space) == frozenset()
        assert hint.removed_devices("org") == {B2}
        return "org"

    hint = TailnetDeviceOwners(
        lambda: {"tailnets": [{**_tailnet("org", A1), "members": [_row(A1), _row(B2, "tombstone")]}]},
        tailnet_of=tailnet_of,
    )
    assert hint.removed_devices("space") == {B2}
    assert hint.removed_devices("space") == {B2}
    assert calls == ["space"]


def test_an_early_removal_check_does_not_refuse_a_device_that_joins_next() -> None:
    roster = {"tailnets": [{**_tailnet("org", A1), "members": [_row(A1)]}]}
    hint = TailnetDeviceOwners(lambda: roster, clock=lambda: 0.0, tailnet_of=lambda _space: "org")
    assert hint.removed_devices("space") == frozenset()

    roster["tailnets"][0]["members"].append(_row(B1))

    assert hint.lookup_with_status(B1) == (hint(B1), False)
    assert hint(B1) is not None
    assert hint.removed_devices("space") == frozenset()


def test_a_roster_that_does_not_answer_is_read_once_for_each_check() -> None:
    now, reads, rows = [0.0], [], [_marked("org")]

    def status():
        reads.append(now[0])
        if rows[0] is None:
            now[0] += 2.0
            raise TimeoutError("roster read timed out")
        return rows[0]

    hint = TailnetDeviceOwners(status, clock=lambda: now[0], tailnet_of=lambda _space: "org")
    assert hint.removed_devices("org") == {B2}
    now[0], rows[0] = 10.0, None
    reads.clear()

    for _ in range(3):
        assert hint.removed_devices("org") == {B2}
        assert hint.lookup_with_status(A1) == (None, True)

    assert reads == [10.0, 12.0]
    now[0], rows[0] = 20.0, {"tailnets": [_tailnet("org", B2)]}
    assert hint.removed_devices("org") == frozenset()


def test_a_failed_member_check_does_not_hold_back_the_first_read_for_removals() -> None:
    answers: list[object] = [TimeoutError("starting"), _marked("org")]

    def status() -> dict:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    hint = TailnetDeviceOwners(status, clock=lambda: 0.0, tailnet_of=lambda _space: "org")
    assert hint.lookup_with_status(A1) == (None, True)
    assert hint.removed_devices("org") == {B2}


def test_a_removal_counts_from_the_first_roster_that_is_read(rig: Rig) -> None:
    rig.mark("tombstone", A1, B1)
    known, rig.rosters[B1] = rig.rosters[B1], None
    rig.reopen(rig.b1)

    with pytest.raises(SyncError) as unread:
        rig.b1.sync(rig.space).sync_from(B2)
    assert (unread.value.code, unread.value.details["reason"]) == ("not-a-member", "roster-unavailable")
    rig.b2.sync(rig.space).sync_from(B1)

    rig.rosters[B1] = known
    rig.bind(rig.b1)
    for puller, supplier in ((rig.b1, B2), (rig.b2, B1)):
        with pytest.raises(SyncError) as refused:
            puller.sync(rig.space).sync_from(supplier)
        assert refused.value.code == "not-a-member"


def test_an_unreadable_roster_for_removals_leaves_the_member_check_its_own_read() -> None:
    answers: list[object] = [RuntimeError("starting"), {"tailnets": [{**_tailnet("org", A1), "members": [_row(A1)]}]}]

    def status() -> dict:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    hint = TailnetDeviceOwners(status, clock=lambda: 0.0, tailnet_of=lambda _space: "org")
    assert hint.removed_devices("space") == frozenset()
    assert hint(A1) is not None


def test_a_removed_holder_does_not_end_the_wait_for_a_busy_one(rig: Rig, peers: Peers, monkeypatch) -> None:
    rounds, pull = state_sync.HolderRounds, state_sync.StateSpaceSync.sync_from
    asked: list[str] = []

    def sync_from(self, supplier, **limits):
        if self.node_id == "node-c1":
            asked.append(supplier)
            if asked == [A1]:
                raise SyncError("busy", "the holder answers other requests", reason="busy")
        return pull(self, supplier, **limits)

    monkeypatch.setattr(state_sync, "HolderRounds", lambda _holders, *rest: rounds([A1, B2], *rest))
    monkeypatch.setattr(state_sync.StateSpaceSync, "sync_from", sync_from)
    rig.mark("tombstone", A1, B1)
    joiner = peers.add("node-c1", ALICE)
    rig.rosters["node-c1"] = [deepcopy(rig.rosters[A1][0])]
    rig.bind(joiner)

    joiner.fs.join(rig.space)

    assert asked[:2] == [A1, A1]
    assert f"before-{A1}.md" in rig.names(joiner)


def _marked(tailnet: str) -> dict[str, object]:
    return {"tailnets": [{**_tailnet(tailnet, A1), "members": [_row(A1), _row(B2, "tombstone")]}]}


def test_a_late_answer_does_not_count_for_a_newer_roster() -> None:
    now = [0.0]
    entered, release = Event(), Event()
    answers = ["new", "new"]

    def tailnet_of(_space: str) -> str:
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
            return "old"
        return answers.pop(0)

    hint = TailnetDeviceOwners(lambda: _marked("new"), clock=lambda: now[0], tailnet_of=tailnet_of)
    late = Thread(target=hint.removed_devices, args=("space",))
    late.start()
    assert entered.wait(5)
    now[0] = 100.0
    assert hint.removed_devices("space") == {B2}
    release.set()
    late.join(5)
    assert not late.is_alive()

    assert hint.removed_devices("space") == {B2}


def test_a_late_failure_keeps_the_organization_found_meanwhile() -> None:
    entered, release = Event(), Event()

    def tailnet_of(_space: str) -> str:
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
            raise OrgFsError("unavailable", {})
        return "new"

    hint = TailnetDeviceOwners(lambda: _marked("new"), clock=lambda: 0.0, tailnet_of=tailnet_of)
    late = Thread(target=hint.removed_devices, args=("space",))
    late.start()
    assert entered.wait(5)
    assert hint.removed_devices("space") == {B2}
    release.set()
    late.join(5)
    assert not late.is_alive()

    assert hint.removed_devices("space") == {B2}


def test_an_organization_found_while_a_failure_is_logged_is_kept() -> None:
    answers: list[object] = [OrgFsError("unavailable", {}), "new"]
    events: list[str] = []

    def tailnet_of(_space: str) -> str:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return str(answer)

    def log(_level: str, event: str, **_fields: object) -> None:
        events.append(event)
        other = Thread(target=hint.removed_devices, args=("space",))
        other.start()
        other.join(5)
        assert not other.is_alive()

    hint = TailnetDeviceOwners(lambda: _marked("new"), clock=lambda: 0.0, tailnet_of=tailnet_of, log=log)
    hint.removed_devices("space")

    assert hint.removed_devices("space") == {B2}
    assert events == ["orgfs.gate.space-tailnet-unresolved"] and answers == []


def test_the_organization_found_is_looked_up_again_while_the_roster_is_unreadable() -> None:
    now, rosters, answers = [0.0], [_marked("new")], ["old", "new"]

    def status() -> dict:
        if not rosters:
            raise TimeoutError("roster read timed out")
        return rosters.pop()

    hint = TailnetDeviceOwners(status, clock=lambda: now[0], tailnet_of=lambda _space: answers.pop(0))
    assert hint.removed_devices("space") == frozenset()
    now[0] = 4.0
    assert hint.removed_devices("space") == frozenset()
    assert answers == ["new"]
    now[0] = 5.0
    assert hint.removed_devices("space") == {B2}
    assert answers == rosters == []


def test_a_failed_search_for_the_organization_waits_before_the_next() -> None:
    now, calls = [0.0], []

    def tailnet_of(space: str) -> str:
        calls.append(space)
        raise OrgFsError("unavailable", {})

    hint = TailnetDeviceOwners(lambda: _marked("org"), clock=lambda: now[0], tailnet_of=tailnet_of)
    for _ in range(3):
        assert hint.removed_devices("space") == frozenset()
    assert calls == ["space"]
    now[0] = 1.0
    hint.removed_devices("space")
    assert calls == ["space", "space"]


def test_a_roster_that_only_the_removal_check_reads_is_reported_when_unreadable() -> None:
    events: list[str] = []

    def status() -> dict:
        raise TimeoutError("roster read timed out")

    hint = TailnetDeviceOwners(
        status, clock=lambda: 0.0, tailnet_of=lambda _space: "org",
        log=lambda _level, event, **_fields: events.append(event),
    )
    assert hint.removed_devices("space") == frozenset()
    assert events == ["orgfs.gate.roster-unavailable"]
