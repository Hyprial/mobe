"""The group log in the owner's chat space (slice GC1)."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import dataclasses
import json
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.spaces import OWNER_HOME_KIND, OWNER_HOME_NAME
from mobe.core.app.composition.conversations.placement import (
    OwnerHomeGroupPlacement,
    OwnerHomePlacement,
)
from mobe.core.domain.messaging.conversations import ConversationDocuments, RecordUnavailable
from mobe.core.domain.messaging.conversations.groups import GroupLog, fold_group
from mobe.core.domain.messaging.conversations.groups import log as group_log
from mobe.core.domain.messaging.conversations.groups import model as group_model
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from tests.support.actor_hosts import module_actor_host_registry
from tests.daemon.conversations.conversation_support import FlakyOrgFs, home_space
from tests.daemon.conversations.groups.group_support import (
    GROUP,
    OWNER,
    REVIEWER,
    WORKER,
    added,
    created,
    message,
)


def _placement(fs) -> OwnerHomeGroupPlacement:
    return OwnerHomeGroupPlacement(OwnerHomePlacement(SimpleNamespace(), fs=fs), OWNER)


def _log(fs) -> GroupLog:
    return GroupLog(placement=_placement(fs))


def _files(fs, space: str) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {}
    for node in fs.listdir(space, "conversations", recursive=True):
        if node.kind == "doc":
            content, _ = fs.read_text(space, node.path)
            found[str(node.path)] = sorted(
                (json.loads(value) for value in json.loads(content).values()),
                key=lambda block: (block["createdAtMs"], block["entryId"]),
            )
    return found


class _FixedPlacement:
    """Writes to one chosen home; reads the union of the tagged homes."""

    def __init__(self, fs, homes: list[str]) -> None:
        self._fs = fs
        self.homes = homes
        self.target = homes[0]

    def fs(self):
        return self._fs

    def read_fs(self):
        return self._fs

    def read_spaces(self, fs):
        return tuple(self.homes)

    def write_space(self):
        return self.target


def _homes(fs, count: int) -> list[str]:
    homes = []
    for _ in range(count):
        info = fs.create_space(OWNER_HOME_NAME)
        fs.update_space_meta(info.space_id, {"kind": OWNER_HOME_KIND})
        homes.append(info.space_id)
    return homes


def test_append_and_read_round_trip() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    log = _log(fs)
    entries = [created(1), added(WORKER, at=2), message("m1", OWNER, at=3)]
    stored = log.append(GROUP, entries)
    assert set(stored) == {"e-created", entries[1].entry_id, "m1"}
    assert log.read(GROUP) == tuple(entries)
    space = home_space(fs)
    assert list(_files(fs, space)) == [f"conversations/{GROUP}.blocks"]
    assert [line["entryId"] for line in _files(fs, space)[
        f"conversations/{GROUP}.blocks"]] == ["e-created",
                                                              entries[1].entry_id, "m1"]


def test_a_read_orders_a_long_group_once_and_encodes_nothing(monkeypatch) -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    log = _log(fs)
    entries = [created(1), added(WORKER, at=2)]
    entries += [message(f"m{index:04}", OWNER, at=10 + index) for index in range(1000)]
    log.append(GROUP, entries)
    encoded, sorts = [], []
    real_line, real_order = type(entries[0]).to_line, group_model.ordered

    def to_line(entry):
        encoded.append(entry.entry_id)
        return real_line(entry)

    def order(rows):
        sorts.append(1)
        return real_order(rows)

    monkeypatch.setattr(type(entries[0]), "to_line", to_line)
    monkeypatch.setattr(group_model, "ordered", order)
    monkeypatch.setattr(group_log, "ordered", order)
    read = log.read_status(GROUP)
    assert (len(encoded), len(sorts)) == (0, 1)
    assert read.entries == tuple(entries)
    assert read.state == fold_group(entries)


def test_appending_the_same_entry_id_twice_is_a_no_op() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    log = _log(fs)
    log.append(GROUP, [created(1)])
    space = home_space(fs)
    before = _files(fs, space)
    stored = log.append(GROUP, [created(1)])
    assert stored == {"e-created": created(1)}
    assert _files(fs, space) == before
    log.append(GROUP, [created(1), message("m1", OWNER, at=2), message("m1", OWNER, at=2)])
    assert [entry.entry_id for entry in log.read(GROUP)] == ["e-created", "m1"]


def test_large_blocks_stay_in_one_file_and_replays_do_not_append() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    log = _log(fs)
    big = "x" * (150 * 1024)
    first = message("m1", OWNER, at=1, text=big)
    second = message("m2", OWNER, at=2, text=big)
    log.append(GROUP, [first, second])
    space = home_space(fs)
    assert len(_files(fs, space)) == 1
    before = _files(fs, space)
    log.append(GROUP, [first, second])
    assert _files(fs, space) == before
    log.append(GROUP, [message("m3", OWNER, at=3)])
    after = _files(fs, space)
    assert [line["entryId"] for line in after[
        f"conversations/{GROUP}.blocks"]] == ["m1", "m2", "m3"]
    assert [entry.entry_id for entry in log.read(GROUP)] == ["m1", "m2", "m3"]


def test_two_writers_share_one_document() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    first, second = _log(fs), _log(fs)
    first.append(GROUP, [created(1), added(WORKER, at=2)])
    second.append(GROUP, [added(REVIEWER, at=3, writer="node-b"),
                          message("m1", OWNER, at=4, writer="node-b")])
    second.append(GROUP, [added(WORKER, at=2)])
    files = _files(fs, home_space(fs))
    assert sorted(files) == [f"conversations/{GROUP}.blocks"]
    assert [line["entryId"] for line in files[f"conversations/{GROUP}.blocks"]] == [
        "e-created", added(WORKER, at=2).entry_id, added(REVIEWER, at=3).entry_id, "m1"]
    assert first.read(GROUP) == second.read(GROUP)
    state = fold_group(first.read(GROUP))
    assert [m.member_id for m in state.members] == [OWNER, WORKER, REVIEWER]


def test_two_home_spaces_read_as_one_union() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    homes = _homes(fs, 2)
    placement = _FixedPlacement(fs, homes)
    log = GroupLog(placement=placement)
    log.append(GROUP, [created(1)])
    placement.target = homes[1]
    log.append(GROUP, [added(WORKER, at=2), created(1)])
    assert [entry.entry_id for entry in log.read(GROUP)] == ["e-created",
                                                            added(WORKER, at=2).entry_id]
    assert [[line["entryId"] for line in lines]
            for lines in _files(fs, homes[1]).values()] == [[added(WORKER, at=2).entry_id]]


def test_an_entry_that_would_not_read_back_is_refused_before_any_write() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    log = _log(fs)
    broken = dataclasses.replace(message("m1", OWNER, at=1), intent=None)
    with pytest.raises(ValueError):
        log.append(GROUP, [broken])
    assert list(fs.spaces()) == []


def test_the_owner_home_placement_reads_every_home() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    homes = _homes(fs, 2)
    seeded = GroupLog(placement=_FixedPlacement(fs, [max(homes)]))
    seeded.append(GROUP, [created(1)])
    log = _log(fs)
    log.append(GROUP, [added(WORKER, at=2)])
    assert _files(fs, min(homes))
    assert [entry.entry_id for entry in log.read(GROUP)] == ["e-created",
                                                            added(WORKER, at=2).entry_id]


def test_a_read_never_creates_a_space() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    log = _log(fs)
    assert log.read(GROUP) == ()
    assert list(fs.spaces()) == []
    assert home_space(fs) is None


def test_a_read_of_an_unknown_group_is_empty() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    log = _log(fs)
    log.append(GROUP, [created(1)])
    assert log.read("g." + "b" * 26) == ()


def test_entries_naming_another_group_are_ignored() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    log = _log(fs)
    log.append(GROUP, [created(1)])
    other = "g." + "c" * 26
    space = home_space(fs)
    path = f"conversations/{other}.blocks"
    fs.write_text(space, path, json.dumps({"e-created": created(1).to_line()}), blocks=True)
    assert log.read(other) == ()


def test_an_unavailable_orgfs_is_record_unavailable() -> None:
    flaky = FlakyOrgFs(LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    log = _log(flaky)
    log.append(GROUP, [created(1)])
    flaky.down = True
    with pytest.raises(RecordUnavailable):
        log.append(GROUP, [message("m1", OWNER, at=2)])
    with pytest.raises(RecordUnavailable):
        log.read(GROUP)


def test_a_group_id_is_required() -> None:
    log = _log(LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    with pytest.raises(ValueError):
        log.append("c." + "a" * 26, [created(1)])
    with pytest.raises(ValueError):
        log.read("../cells")


def test_direct_reader_ignores_group_files() -> None:
    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    _log(fs).append(GROUP, [created(1), added(WORKER, at=2), message("m1", OWNER, at=3)])
    placement = OwnerHomePlacement(SimpleNamespace(), fs=fs)
    documents = ConversationDocuments(
        fs=placement.read_fs,
        spaces=lambda reader: placement.read_spaces(reader, OWNER),
    )
    assert documents.known_cells() == {}
    assert documents.cell_entries(GROUP) == ()


def test_groups_lists_files_in_every_home() -> None:
    """Slice GC2: the list enumeration; no space is created and stray names are skipped."""

    fs = FlakyOrgFs(LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    homes = _homes(fs.inner, 2)
    placement = _FixedPlacement(fs, homes)
    log = GroupLog(placement=placement)
    assert log.groups() == ()
    other = "g." + "d" * 26
    log.append(GROUP, [created(1)])
    placement.target = homes[1]
    log.append(other, [dataclasses.replace(created(1), conversation_id=other)])
    fs.inner.mkdir(homes[1], "conversations/not-a-group")
    assert log.groups() == tuple(sorted((GROUP, other)))
    assert _log(LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))).groups() == ()
    homes_log = _log(fs)
    assert homes_log.groups() == tuple(sorted((GROUP, other)))
    fs.down = True
    with pytest.raises(RecordUnavailable):
        homes_log.groups()


class _InterleavingOrgFs:
    """Hold one file write at the local snapshot boundary."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.first_writer: int | None = None
        self.other_read = threading.Event()

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def read_text_snapshot(self, space, path):
        if self.first_writer not in (None, threading.get_ident()):
            self.other_read.set()
        return self.inner.read_text_snapshot(space, path)

    def write_text(self, space, path, content, **options):
        if self.first_writer is None:
            self.first_writer = threading.get_ident()
            self.other_read.wait(timeout=0.5)
        return self.inner.write_text(space, path, content, **options)


def test_concurrent_appends_of_one_daemon_both_land() -> None:
    """E2E-031 GC-11: two members replying at once must not fail the second as stale."""

    fs = LocalOrgFs(author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    _log(fs).append(GROUP, [created(1), added(WORKER, at=2), added(REVIEWER, at=3)])
    racing = _InterleavingOrgFs(fs)
    failures: list[BaseException] = []

    def reply(entry_id: str, author: str) -> None:
        try:
            _log(racing).append(GROUP, [message(entry_id, author, at=4)])
        except BaseException as error:  # noqa: BLE001 - collected for the assertion below
            failures.append(error)

    first = threading.Thread(target=reply, args=("m-worker", WORKER))
    first.start()
    while racing.first_writer is None and first.is_alive():
        time.sleep(0.005)
    second = threading.Thread(target=reply, args=("m-reviewer", REVIEWER))
    second.start()
    first.join(timeout=10)
    second.join(timeout=10)
    assert failures == []
    assert {"m-worker", "m-reviewer"} <= {entry.entry_id for entry in _log(fs).read(GROUP)}


def test_group_documents_use_only_an_existing_exact_participant_space(tmp_path) -> None:
    from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime

    bob = "user:bob"
    root = tmp_path / "replica"
    runtime = OrgFsRuntime(root, node_id="node-a", author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        fs = runtime.facade
        homes = OwnerHomePlacement(None, fs=fs)
        private = homes.write_space(OWNER)
        placement = OwnerHomeGroupPlacement(homes, OWNER, participants=(bob, OWNER))
        log = GroupLog(placement=placement)
        with pytest.raises(RecordUnavailable):
            log.append(GROUP, [created()])
        shared = fs.create_space("mobe-chat").space_id
        fs.invite(shared, bob)
        fs.update_space_meta(shared, {"kind": "mobe-chat", "owners": sorted((OWNER, bob))})
        log.append(GROUP, [created()])
        assert _files(fs, shared)
        assert not _log(fs).read(GROUP)
        assert [row.user for row in fs.members(private)] == [OWNER]
    finally:
        runtime.close()

    runtime = OrgFsRuntime(root, node_id="node-a", author=OWNER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        fs = runtime.facade
        homes = OwnerHomePlacement(None, fs=fs)
        placement = OwnerHomeGroupPlacement(homes, OWNER, participants=(OWNER, bob, bob))
        log = GroupLog(placement=placement)
        assert log.read(GROUP) == (created(),)
        fs.invite(shared, "user:carol")
        assert log.read(GROUP) == ()
        with pytest.raises(RecordUnavailable):
            log.append(GROUP, [message("m1", OWNER, at=3)])
    finally:
        runtime.close()


@pytest.fixture
def chat_peers(tmp_path, monkeypatch):
    from tests.daemon.orgfs.mesh.replication.state_support import open_state_peers

    yield from open_state_peers(tmp_path, monkeypatch)


def test_two_owners_recover_the_shared_document_without_admitting_a_teammate(chat_peers) -> None:
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
    from tests.daemon.orgfs.mesh.replication.state_support import shared_space
    from tests.daemon.orgfs.runtime_state.support import eventually

    alice = chat_peers.add("node-a", OWNER)
    bob = chat_peers.add("node-b", "user:bob")
    carol = chat_peers.add("node-c", "user:carol")
    shared_space(chat_peers, alice, bob, carol, name="team")
    participants = (alice.author, bob.author)
    space = shared_space(chat_peers, alice, bob, name="mobe-chat")
    alice.fs.update_space_meta(space, {"kind": "mobe-chat", "owners": sorted(participants)})

    def log(peer):
        homes = OwnerHomePlacement(None, fs=peer.fs)
        placement = OwnerHomeGroupPlacement(homes, peer.author, participants=participants)
        return GroupLog(placement=placement)

    first = created()
    reply = message("reply", bob.author, at=2, writer=bob.node_id)
    log(alice).append(GROUP, [first])
    other_group = "g.aaaaaaaaaaaaaaaaaaaaaaaaaa"
    other = dataclasses.replace(created(title="second conversation"), conversation_id=other_group)
    log(alice).append(other_group, [other])

    def expect(peer, entries):
        peer.sync(space).sync_from(bob.node_id if peer is alice else alice.node_id)
        assert log(peer).read(GROUP) == entries

    eventually(lambda: expect(bob, (first,)))
    log(bob).append(GROUP, [reply])
    eventually(lambda: expect(alice, (first, reply)))
    bob.close()
    bob.open()
    assert log(bob).read(GROUP) == (first, reply)
    assert log(bob).read(other_group) == (other,)
    with pytest.raises(OrgFsError) as refused:
        carol.fs.join(space)
    assert refused.value.code == "not-a-member"
    assert space not in {item.space_id for item in carol.fs.spaces()}
