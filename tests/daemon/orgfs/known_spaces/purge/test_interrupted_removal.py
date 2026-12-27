"""The next start finishes the removal of a lost space that a crash interrupted after the rename."""

import json
import shutil

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.known_spaces.support import damage, inventory, seed_inventory, writer
from tests.daemon.orgfs.known_spaces.purge.test_removed_space import Organization
from tests.daemon.orgfs.lifecycle.test_shared_blob_reclamation import peers as peers
from tests.daemon.orgfs.runtime_state.support import reclaim_until, snapshot

UNFINISHED = "orgfs.space.removal-unfinished"


@pytest.fixture
def events(monkeypatch):
    seen = []
    log = OrgFsRuntime._log

    def record(node, level, event, **fields):
        seen.append((event, fields))
        log(node, level, event, **fields)

    monkeypatch.setattr(OrgFsRuntime, "_log", record)
    return seen


def interrupt(home, runtime, monkeypatch):
    """Stop the purge of a lost space after its directory was renamed; both spaces have a saved checkout."""
    first = runtime(home)
    healthy = first.facade.create_space("healthy").space_id
    lost = first.facade.create_space("lost").space_id
    first.close()
    seed_inventory(home, healthy, lost, replace=True)
    directory = home / "orgfs" / "spaces" / lost
    damage(directory, "marked-no-writes")
    config = home / "orgfs" / "checkouts.json"
    config.write_text(json.dumps({"schemaVersion": 1, "spaces": [healthy, lost]}), encoding="utf-8")
    node = runtime(home)
    retired = directory.with_name(f".discard-{lost}")
    remove = node._remove_fenced_tree

    def stop(fence, *args, **kwargs):
        if fence.path == retired:
            raise OSError("stopped after the rename")
        return remove(fence, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(node, "_remove_fenced_tree", stop)
        with pytest.raises(OrgFsError, match="space-purge-incomplete"):
            node.purge_space(lost)
    node.close()
    assert retired.is_dir() and not directory.exists()
    assert inventory(home) == {healthy, lost}
    config.write_text(json.dumps({"schemaVersion": 1, "spaces": [healthy, lost]}), encoding="utf-8")
    return healthy, lost, directory, retired, config


def test_the_next_start_takes_the_space_off_the_list(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    healthy, lost, _directory, retired, config = interrupt(home, runtime, monkeypatch)
    node = runtime(home)
    assert not retired.exists() and not node.facade.has_refused_space(lost)
    assert inventory(home) == {healthy}
    assert json.loads(config.read_text(encoding="utf-8"))["spaces"] == [healthy]
    unused = node.blobs.put(healthy, b"unused content", reason="test")
    node.blobs.release(healthy, unused)
    node.blobs.queue_reclaims(None, (unused,))
    reclaim_until(node, lambda: not node.blobs.contains(unused))
    node.close()
    node = runtime(home)
    assert not node.facade.has_refused_space(lost)
    assert node.facade.create_space("again", space_id=lost).space_id == lost


def test_a_failed_deletion_names_the_restart_that_finishes_it(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    first = runtime(home)
    lost = first.facade.create_space("lost").space_id
    first.close()
    seed_inventory(home, lost, replace=True)
    directory = home / "orgfs" / "spaces" / lost
    damage(directory, "marked-no-writes")
    node = runtime(home)
    retired, remove = directory.with_name(f".discard-{lost}"), shutil.rmtree

    def deny(target, *args, **kwargs):
        if target == retired:
            raise PermissionError("injected failure to delete the renamed directory")
        return remove(target, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(shutil, "rmtree", deny)
        with pytest.raises(OrgFsError) as stopped:
            node.purge_space(lost)
    assert (stopped.value.code, stopped.value.details["resumable"]) == ("space-purge-incomplete", False)
    assert "Restart the daemon to finish the removal" in stopped.value.message
    assert "still listed then, run the purge again" in stopped.value.message
    assert retired.is_dir() and lost in inventory(home)
    node.close()
    node = runtime(home)
    assert not retired.exists() and lost not in inventory(home)
    assert node.facade.create_space("again", space_id=lost).space_id == lost


@pytest.mark.parametrize("parent", ["spaces", "replica"])
def test_a_directory_that_was_put_back_stays_listed(tmp_path, runtime, monkeypatch, parent):
    home = tmp_path / "home"
    _healthy, lost, _directory, retired, _config = interrupt(home, runtime, monkeypatch)
    back = home / "orgfs" / parent / lost
    back.mkdir(parents=True)
    (back / "note.txt").write_bytes(b"put back")
    before = snapshot(back)
    runtime(home)
    assert lost in inventory(home)
    assert not retired.exists() and snapshot(back) == before


def test_a_leave_finished_at_the_start_frees_a_permission_space_that_could_not_be_opened(peers, monkeypatch):
    """The refusal stays until the next start, but it must not put the removed space on the list again."""
    organization = Organization(peers)
    member, acl = organization.member, organization.acl
    member.fs.write_text(acl, "local.md", "local content")
    discard = OrgFsRuntime._discard_member_replica

    def stop(node, space_id):
        if space_id == acl:
            raise OSError("stopped during the leave")
        discard(node, space_id)

    with monkeypatch.context() as fault:
        fault.setattr(OrgFsRuntime, "_discard_member_replica", stop)
        with pytest.raises(OSError, match="stopped during the leave"):
            organization.leave()
    member.close()
    directory = member.spaces_root / acl
    for name in ("meta.state", "meta.delta"):
        (directory / name).unlink(missing_ok=True)
    member.open()
    assert organization.completed() and not directory.exists()
    assert member.fs.has_refused_space(acl)
    member.close()
    assert not organization.listed()
    node = member.open()
    assert not member.fs.has_refused_space()
    healthy = member.fs.create_space("healthy").space_id
    unused = node.blobs.put(healthy, b"unused content", reason="test")
    node.blobs.release(healthy, unused)
    node.blobs.queue_reclaims(None, (unused,))
    reclaim_until(node, lambda: not node.blobs.contains(unused))
    assert member.fs.create_space("again", space_id=acl).space_id == acl


def test_a_lost_space_stays_listed_when_its_old_directory_cannot_be_checked(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    first = runtime(home)
    lost = first.facade.create_space("lost").space_id
    first.close()
    seed_inventory(home, lost, replace=True)
    damage(home / "orgfs" / "spaces" / lost, "missing")

    def deny(_node, _space_id):
        raise PermissionError("injected failure to look at the directory")

    with monkeypatch.context() as fault:
        fault.setattr(OrgFsRuntime, "_replica_exists", deny)
        node = runtime(home)
    assert node.facade.has_refused_space(lost) and lost in inventory(home)


def test_a_failed_list_update_does_not_stop_the_start(tmp_path, runtime, monkeypatch, events):
    home = tmp_path / "home"
    healthy, lost, _directory, retired, _config = interrupt(home, runtime, monkeypatch)
    with monkeypatch.context() as fault:
        fault.setattr("mobe.core.edge.adapters.storage.replicated_spaces.storage.blob_authority._BLOB_CALL_TIMEOUT", 0.2)
        with writer(home):
            node = runtime(home)
    assert [fields["spaceId"] for event, fields in events if event == UNFINISHED] == [lost]
    assert {info.space_id for info in node.facade.spaces()} == {healthy}
    assert not retired.exists()
    with pytest.raises(OrgFsError) as refused:
        node.facade.space_meta(lost)
    assert refused.value.details["reason"] == "space-inventory-unavailable"
    assert node.purge_space(lost)["purged"]
    assert not node.facade.has_refused_space(lost)


def test_a_discard_of_an_unlisted_space_needs_no_list_update(tmp_path, runtime, monkeypatch, events):
    home = tmp_path / "home"
    healthy, lost, _directory, retired, config = interrupt(home, runtime, monkeypatch)
    seed_inventory(home, healthy, replace=True)
    config.unlink()
    with monkeypatch.context() as fault:
        fault.setattr("mobe.core.edge.adapters.storage.replicated_spaces.storage.blob_authority._BLOB_CALL_TIMEOUT", 0.2)
        with writer(home):
            node = runtime(home)
    assert UNFINISHED not in {event for event, _fields in events}
    assert not retired.exists() and not node.facade.has_refused_space(lost)
    assert {info.space_id for info in node.facade.spaces()} == {healthy}


def test_the_log_names_each_lost_space_the_pause_and_both_ways_out_once(tmp_path, runtime, events):
    home = tmp_path / "home"
    first = runtime(home)
    lost = {first.facade.create_space(name).space_id for name in ("one", "two")}
    first.close()
    seed_inventory(home, *lost, replace=True)
    for space_id in lost:
        damage(home / "orgfs" / "spaces" / space_id, "missing")
    node = runtime(home)
    for _ in range(3):
        node._maintain_spaces(0)
    told = [fields for event, fields in events if event == "orgfs.space.unavailable"]
    assert sorted(fields["spaceId"] for fields in told) == sorted(lost)
    for fields in told:
        assert "unused content is kept for all spaces" in fields["detail"]
        assert "is back and the daemon was restarted" in fields["detail"]
        assert f"mobe org fs purge run {fields['spaceId']}" in fields["detail"]
