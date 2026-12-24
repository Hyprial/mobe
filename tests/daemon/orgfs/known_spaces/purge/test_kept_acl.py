"""An access list that a leave keeps for another space stays on the list and usable (#2313 with #2103)."""

import pytest

from tests.daemon.orgfs.known_spaces.support import inventory
from tests.daemon.orgfs.lifecycle.retained.support import Departure
from tests.daemon.orgfs.runtime_state.support import eventually


@pytest.fixture
def departure(tmp_path):
    case = Departure(tmp_path)
    try:
        yield case
    finally:
        case.peers.close()


def _assert_only_the_acl_is_listed(departure):
    member = departure.member
    assert departure.completed()

    def listed():
        member.runtime._maintain_known_spaces()
        assert inventory(member.state_dir) & {departure.directory, departure.acl} == {departure.acl}

    eventually(listed)
    assert not member.fs.has_refused_space(departure.acl)
    assert departure.acl not in member.runtime._purging_spaces
    departure.assert_readable()


@pytest.mark.parametrize("kind", ["refused", "unreadable"])
def test_a_leave_keeps_the_row_of_an_acl_it_keeps(departure, kind):
    departure.member.close()
    departure.add_other(kind)
    departure.member.open()
    departure.leave()
    _assert_only_the_acl_is_listed(departure)
    departure.member.reopen()
    _assert_only_the_acl_is_listed(departure)


def test_a_leave_finished_at_the_start_keeps_the_row_of_an_acl_it_keeps(departure, monkeypatch):
    departure.interrupt(monkeypatch, "prepared")
    departure.add_other("loaded")
    departure.member.reopen()
    assert not departure.record_path.exists()
    _assert_only_the_acl_is_listed(departure)


def test_an_acl_whose_directory_is_lost_does_not_stop_the_leave(departure, monkeypatch):
    """The row alone is no local copy to keep: the leave takes it off the list and completes."""
    departure.interrupt(monkeypatch, "before-record")
    departure.member.close()
    lost = departure.path(departure.acl)
    lost.rename(departure.member.state_dir / "moved-away")
    departure.member.open()
    assert departure.completed() and not lost.exists()
    assert inventory(departure.member.state_dir) & {departure.directory, departure.acl} == set()
