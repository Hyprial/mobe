"""A purge or a departure takes a space off the list only when its replica is really gone."""

from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.known_spaces.support import damage, inventory, seed_inventory, writer
from tests.daemon.orgfs.lifecycle.test_shared_blob_reclamation import _join, peers as peers

MEMBER = "user:member"
SOURCE = "user:source"


class Organization:
    """An organization directory and its permission space, joined by a member who does not own them."""

    def __init__(self, peers):
        owner = peers.add("owner", SOURCE)
        self.member = peers.add("member", MEMBER)
        self.directory = str(uuid4())
        self.name = f"group-{self.directory}"
        owner.fs.create_space(self.name, space_id=self.directory)
        self.acl = owner.fs.create_space("policy").space_id
        owner.fs.update_space_meta(self.directory, {"aclSpaceId": self.acl})
        for space_id in (self.directory, self.acl):
            _join(owner, self.member, space_id)
        seed_inventory(self.home, self.directory, self.acl)

    @property
    def home(self):
        return self.member.state_dir

    @property
    def node(self):
        return self.member.runtime

    def leave(self):
        self.node.discard_member_replicas(
            self.name, self.directory, self.acl, expected_owner=SOURCE, operation_id="leave",
        )

    def listed(self):
        return inventory(self.home) & {self.directory, self.acl}

    def completed(self):
        return json.loads(self.node._member_departure_path(self.directory).read_text(encoding="utf-8")).get("complete")

    def interrupt_leave(self, monkeypatch, stop_at, change=lambda path: None):
        """Record the leave, stop before ``stop_at`` is removed, also at the next start, and keep that runtime open."""
        discard = OrgFsRuntime._discard_member_replica

        def stop(node, space_id):
            if space_id == stop_at:
                raise RuntimeError("stopped during the leave")
            discard(node, space_id)

        with monkeypatch.context() as fault:
            fault.setattr(OrgFsRuntime, "_discard_member_replica", stop)
            with pytest.raises(RuntimeError, match="stopped during the leave"):
                self.leave()
            self.member.close()
            change(self.member.spaces_root / stop_at)
            self.member.open()
        assert not self.completed()
        assert {self.directory, self.acl} <= self.node._purging_spaces


@pytest.fixture
def organization(peers):
    return Organization(peers)


@pytest.mark.parametrize("restart", [False, True])
def test_a_busy_ledger_leaves_the_purge_to_be_completed(tmp_path, runtime, restart):
    home = tmp_path / "home"
    node = runtime(home)
    space_id = node.facade.create_space("target").space_id
    seed_inventory(home, space_id)
    node.blobs._store._db.execute("PRAGMA busy_timeout=0")
    with writer(home), pytest.raises(OrgFsError) as refused:
        node.purge_space(space_id)
    assert (refused.value.code, refused.value.details["resumable"]) == ("space-purge-incomplete", True)
    assert space_id in inventory(home) and node._intent_path(space_id).exists()
    if restart:
        node.close()
        node = runtime(home)
    else:
        assert node.purge_space(space_id)["purged"]
    assert space_id not in inventory(home) and not node._intent_path(space_id).exists()
    assert not node.facade.has_refused_space(space_id)


@pytest.mark.parametrize("restart", [False, True])
def test_a_refused_leftover_leaves_the_list_also_on_replay(tmp_path, runtime, monkeypatch, restart):
    home = tmp_path / "home"
    first = runtime(home, author="user:remote")
    space_id = first.facade.create_space("foreign catalog").space_id
    first.close()
    seed_inventory(home, space_id)
    (home / "orgfs" / "spaces" / space_id / "meta.delta").unlink()
    node = runtime(home)

    def stop(*_args):
        raise RuntimeError("stopped after the record")

    if restart:
        with monkeypatch.context() as fault:
            fault.setattr(node, "_retire_space_directory", stop)
            with pytest.raises(OrgFsError, match="space-purge-incomplete"):
                node.purge_space(space_id)
        assert space_id in inventory(home)
        node.close()
        node = runtime(home)
    else:
        assert node.purge_space(space_id)["purged"]
    assert space_id not in inventory(home)
    assert node.facade.create_space("again", space_id=space_id).space_id == space_id


def test_a_purge_finished_at_the_start_keeps_the_block_of_an_unreadable_leave_record(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    first = runtime(home, author="user:remote")
    space_id = first.facade.create_space("foreign catalog").space_id
    first.close()
    seed_inventory(home, space_id)
    (home / "orgfs" / "spaces" / space_id / "meta.delta").unlink()
    node = runtime(home)

    def stop(*_args):
        raise RuntimeError("stopped after the record")

    with monkeypatch.context() as fault:
        fault.setattr(node, "_retire_space_directory", stop)
        with pytest.raises(OrgFsError, match="space-purge-incomplete"):
            node.purge_space(space_id)
    node.close()
    records = home / "orgfs" / "member-departures"
    records.mkdir()
    (records / f"{uuid4()}.json").write_text("{", encoding="utf-8")
    node = runtime(home)
    assert space_id not in inventory(home) and not node._intent_path(space_id).exists()
    with pytest.raises(OrgFsError, match=BLOCKED):
        node.facade.create_space("again", space_id=space_id)
    _refuse_join(node, space_id)


def test_a_directory_put_back_during_the_purge_stays_listed(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    space_id = node.facade.create_space("target").space_id
    seed_inventory(home, space_id)
    directory = home / "orgfs" / "spaces" / space_id
    delete = node._delete_space_storage

    def delete_then_restore(*args):
        delete(*args)
        directory.mkdir()

    monkeypatch.setattr(node, "_delete_space_storage", delete_then_restore)
    with pytest.raises(OrgFsError, match="space-purge-incomplete"):
        node.purge_space(space_id)
    assert directory.is_dir() and space_id in inventory(home)


def test_a_departure_takes_both_spaces_off_the_list(organization):
    organization.leave()
    assert organization.completed()
    assert organization.listed() == set()


def test_a_busy_ledger_leaves_the_departure_to_be_completed(organization):
    organization.node.blobs._store._db.execute("PRAGMA busy_timeout=0")
    with writer(organization.home), pytest.raises(Exception):
        organization.leave()
    assert not organization.completed()
    assert organization.listed() == {organization.directory, organization.acl}
    organization.member.reopen()
    assert organization.completed()
    assert organization.listed() == set()


@pytest.mark.parametrize("shape", ["missing", "empty"])
def test_an_interrupted_leave_forgets_a_lost_permission_space_only_if_it_is_missing(organization, monkeypatch, shape):
    acl = organization.acl
    organization.interrupt_leave(monkeypatch, acl, lambda path: damage(path, shape))
    organization.member.reopen()
    assert organization.completed() is (True if shape == "missing" else None)
    assert organization.listed() == (set() if shape == "missing" else {acl})
    assert organization.node.facade.has_refused_space(acl) is (shape == "empty")


def test_a_leave_waits_for_a_running_purge(organization, monkeypatch):
    node = organization.node
    finish, started = node._finish_member_departure, Event()

    def note(*args, **kwargs):
        started.set()
        finish(*args, **kwargs)

    monkeypatch.setattr(node, "_finish_member_departure", note)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with node._space_purge_lock:
            leaving = pool.submit(organization.leave)
            assert not started.wait(1)
            assert not node._member_departure_path(organization.directory).exists()
            assert not leaving.done()
        leaving.result(timeout=10)
    assert started.is_set() and organization.completed()


def test_a_completed_leave_answers_during_a_purge(organization):
    organization.leave()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with organization.node._space_purge_lock:
            repeated = pool.submit(organization.leave)
            error = repeated.exception(timeout=5)
    assert error is None


BLOCKED = "pending or undergoing local purge"


def _lose_layout_and_metadata(directory):
    """The next start refuses the space with a reason that allows a purge without a confirmation."""
    for file in (directory / "space.json", *directory.glob("meta.*")):
        file.unlink()


def _refuse_join(node, space_id):
    with pytest.raises(OrgFsError) as refused:
        node.join(space_id)
    assert (refused.value.code, refused.value.details["spaceId"]) == ("unknown-space", space_id)


@pytest.mark.parametrize("space", ["permissions", "directory"])
def test_a_purge_keeps_the_block_of_an_interrupted_leave(organization, monkeypatch, space):
    """Create is refused for the directory in any case, because its leave record exists."""
    space_id = organization.acl if space == "permissions" else organization.directory
    organization.interrupt_leave(monkeypatch, space_id, _lose_layout_and_metadata)
    node = organization.node
    assert node.facade._refused_spaces[space_id][1]["reason"] == "unknown-space-json"
    assert node.purge_space(space_id)["purged"]
    assert not organization.completed()
    if space == "permissions":
        with pytest.raises(OrgFsError, match=BLOCKED):
            node.facade.create_space("again", space_id=space_id)
    _refuse_join(node, space_id)
    organization.member.reopen()
    assert organization.completed()
    assert organization.listed() == set()
    created = organization.node.facade.create_space("again", space_id=organization.acl)
    assert created.space_id == organization.acl


def test_a_refused_purge_keeps_the_block_of_an_interrupted_leave(organization, monkeypatch):
    """The space stays refused as well, so the test looks at which refusal comes first."""
    acl = organization.acl
    organization.interrupt_leave(monkeypatch, acl, _lose_layout_and_metadata)
    node = organization.node
    detach = node._detach_space

    def detach_then_arrive(space_id):
        detach(space_id)
        (organization.member.spaces_root / space_id / "docs" / "arrived").write_bytes(b"arrived")

    with monkeypatch.context() as fault:
        fault.setattr(node, "_detach_space", detach_then_arrive)
        with pytest.raises(OrgFsError) as refused:
            node.purge_space(acl)
    assert refused.value.details["reason"] == "local-content"
    assert not node._intent_path(acl).exists()
    with pytest.raises(OrgFsError, match=BLOCKED):
        node.facade.create_space("again", space_id=acl)
    _refuse_join(node, acl)


def _lost_space(home, runtime):
    runtime(home).close()
    lost = str(uuid4())
    seed_inventory(home, lost)
    node = runtime(home)
    assert node.facade.has_refused_space(lost)
    records = home / "orgfs" / "member-departures"
    records.mkdir()
    return node, lost, records


@pytest.mark.parametrize("content", ["{", "[" * 100_000], ids=["cut", "nested"])
def test_an_unreadable_leave_record_keeps_the_block(tmp_path, runtime, content):
    home = tmp_path / "home"
    node, lost, records = _lost_space(home, runtime)
    (records / f"{uuid4()}.json").write_text(content, encoding="utf-8")
    assert node.purge_space(lost)["purged"]
    assert lost not in inventory(home)
    with pytest.raises(OrgFsError, match=BLOCKED):
        node.facade.create_space("again", space_id=lost)


@pytest.mark.parametrize("code", [errno.EACCES, errno.EMFILE], ids=["refused", "too-many-open-files"])
def test_leave_records_that_cannot_be_listed_keep_the_block(tmp_path, runtime, monkeypatch, code):
    """``Path.glob`` hides these errors, so an unfinished leave would look like none."""
    home = tmp_path / "home"
    node, lost, records = _lost_space(home, runtime)
    refused = []

    def failing(original):
        def call(path=".", *args, **kwargs):
            if isinstance(path, (str, Path)) and Path(path) == records:
                refused.append(path)
                raise OSError(code, os.strerror(code))
            return original(path, *args, **kwargs)
        return call

    with monkeypatch.context() as fault:
        for name in ("listdir", "scandir"):
            fault.setattr(os, name, failing(getattr(os, name)))
        assert node.purge_space(lost)["purged"]
    assert refused and lost not in inventory(home)
    with pytest.raises(OrgFsError, match=BLOCKED):
        node.facade.create_space("again", space_id=lost)


def test_a_missing_folder_of_leave_records_does_not_block_a_purged_space(tmp_path, runtime):
    home = tmp_path / "home"
    node, lost, records = _lost_space(home, runtime)
    records.rmdir()
    assert node.purge_space(lost)["purged"]
    assert not records.exists()
    assert node.facade.create_space("again", space_id=lost).space_id == lost


def test_a_finished_leave_does_not_block_a_purged_space(tmp_path, runtime):
    home = tmp_path / "home"
    node, lost, records = _lost_space(home, runtime)
    for acl, complete in ((lost, True), (str(uuid4()), None)):
        directory = str(uuid4())
        record = {"org": f"group-{directory}", "directory": directory, "acl": acl, "owner": SOURCE, "operationId": "leave"}
        if complete:
            record["complete"] = True
        (records / f"{directory}.json").write_text(json.dumps(record), encoding="utf-8")
    assert node.purge_space(lost)["purged"]
    assert node.facade.create_space("again", space_id=lost).space_id == lost
