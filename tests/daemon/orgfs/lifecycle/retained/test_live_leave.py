"""A leave in a running daemon keeps a permission space that another space may still use.

Tests named ``test_control_*`` also pass without the change.
"""

import threading
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition import member_departure
from mobe.core.edge.adapters.storage.replicated_spaces.membership.policy import read_space
from tests.daemon.orgfs.lifecycle.retained.support import OTHERS, UNREADABLE
from tests.daemon.orgfs.runtime_state.support import eventually, snapshot, text


KEPT = {
    "refused": (
        "The local copy of this ACL is kept because another organization space on this device names it as its ACL."
    ),
    "unreadable": (
        "The local copy of this ACL is kept because it could not be determined whether another space on this device "
        "still uses it, for example a space that cannot be read or is just being created or joined."
    ),
}


def _beside(departure, kind):
    """Restart the member beside another space that cannot be opened."""
    departure.member.close()
    other = departure.add_other(kind)
    departure.member.open()
    assert departure.member.fs.has_refused_space(other)
    return other


@pytest.mark.parametrize("kind", ["refused", "unreadable"])
def test_acl_stays_beside_a_space_that_cannot_be_opened(departure, monkeypatch, kind):
    other = _beside(departure, kind)
    lines = departure.listen()
    before, other_before = snapshot(departure.path(departure.acl)), snapshot(departure.path(other))
    for _ in range(2):
        departure.leave()
        assert departure.completed()
        assert not departure.path(departure.directory).exists()
        assert snapshot(departure.path(departure.acl)) == before
        assert snapshot(departure.path(other)) == other_before
        departure.assert_readable()
        assert not departure.record_path.exists()
        assert lines.seen == [("warn", "acl-retained", departure.acl, OTHERS[kind])]
        assert lines.details == [KEPT[kind]]
    departure.member.close()
    departure.assert_kept_over_starts(monkeypatch, [])


@pytest.mark.parametrize("moment", ["before-files", "catalog-received"])
def test_acl_stays_while_another_directory_joins(departure, monkeypatch, moment):
    """The directory is already gone: its deletion would wait for the join, as for every running facade command."""
    member, other = departure.member, departure.shared
    departure.interrupt(monkeypatch, "before-record")
    departure.owner.fs.invite(other, member.author, "rw")
    lines, results, threads, decided = departure.listen(), [], [], threading.Event()
    detach = member.fs.detach_space
    owner, method = (member.runtime, "reserve_space_room") if moment == "before-files" else (member.fs, "_refresh_members")
    original = getattr(owner, method)

    def run():
        try:
            departure.leave()
            results.append("left")
        except Exception as error:
            results.append(error)
        finally:
            decided.set()

    def detaching(space, *args, **kwargs):
        if space == departure.acl:
            decided.set()
        return detach(space, *args, **kwargs)

    def has_binding(space):
        return (
            space.info.space_id == other and other in member.fs._joining
            and read_space(space.meta).get("aclSpaceId") == departure.acl
        )

    def during(item, *args, **kwargs):
        value = original(item, *args, **kwargs)
        if not threads and (item == other if moment == "before-files" else has_binding(item)):
            assert departure.path(other).exists() is (moment == "catalog-received")
            threads.append(threading.Thread(target=run))
            threads[0].start()
            assert decided.wait(20)
        return value

    monkeypatch.setattr(member.fs, "detach_space", detaching)
    monkeypatch.setattr(owner, method, during)
    member.fs.join(other)
    threads[0].join(20)
    assert not threads[0].is_alive()
    assert results == ["left"]
    assert departure.completed()
    assert lines.seen == [("warn", "acl-retained", departure.acl, UNREADABLE)]
    assert not departure.path(departure.directory).exists()
    departure.assert_readable()
    eventually(lambda: text(member.fs, other, "about.md") == other or pytest.fail("not joined"))


def test_unexpected_error_of_the_check_leaves_the_acl_and_the_receipt(departure, monkeypatch):
    before = snapshot(departure.path(departure.acl))

    def fail(*_args):
        raise OrgFsError("unavailable", {"spaceId": departure.acl, "reason": "injected"})

    lines = departure.listen()
    with monkeypatch.context() as patch:
        patch.setattr(departure.member.runtime, "_guard_ownerless_departure_acl", fail)
        with pytest.raises(OrgFsError) as error:
            departure.leave()
    assert error.value.code == "unavailable"
    assert not departure.completed()
    assert snapshot(departure.path(departure.acl)) == before
    assert lines.seen == []
    departure.leave()
    assert departure.completed() and not departure.path(departure.acl).exists()


def test_control_both_replicas_are_deleted_without_another_user(departure):
    unrelated = departure.member.fs.create_space("unrelated").space_id
    lines = departure.listen()
    with departure.member.runtime._join_guard(unrelated):
        departure.leave()
    assert departure.completed()
    assert not departure.path(departure.directory).exists() and not departure.path(departure.acl).exists()
    assert not departure.record_path.exists()
    assert lines.seen == []


def test_control_leave_is_refused_beside_a_loaded_directory(departure):
    departure.add_other("loaded")
    with pytest.raises(OrgFsError) as error:
        departure.leave()
    assert error.value.details["reason"] == OTHERS["loaded"]
    assert not departure.receipt_path.exists()
    assert text(departure.member.fs, departure.directory, "about.md") == departure.directory
    departure.assert_readable()


def test_control_repeated_leave_does_not_report_an_acl_that_is_already_gone(departure, monkeypatch):
    write = member_departure.atomic_json_write

    def fail_completion(path, value):
        if value.get("complete"):
            raise OSError("receipt cannot be written")
        write(path, value)

    lines = departure.listen()
    with monkeypatch.context() as patch:
        patch.setattr(member_departure, "atomic_json_write", fail_completion)
        with pytest.raises(OSError, match="receipt cannot be written"):
            departure.leave()
    assert not departure.path(departure.acl).exists() and not departure.completed()
    with departure.member.runtime._join_guard(str(uuid4())):
        departure.leave()
    assert departure.completed()
    assert lines.seen == []
