"""An access list that a leave keeps for another space (#2313) stays on the list of spaces (#2103) and usable.

These tests guard the two changes together. They do not cover unreadable leave records.
"""

import pytest

from tests.daemon.orgfs.known_spaces.support import inventory
from tests.daemon.orgfs.lifecycle.retained.support import Departure
from tests.daemon.orgfs.runtime_state.support import eventually


def _wait_until_listed(departure, expected):
    """Wait for the write first: before the first one ends, there may be no table to read."""
    member = departure.member

    def listed():
        member.runtime._maintain_known_spaces()
        assert not member.runtime._known_spaces.pending
        assert inventory(member.state_dir) & {departure.directory, departure.acl} == expected

    eventually(listed)


@pytest.fixture
def departure(tmp_path):
    case = Departure(tmp_path)
    try:
        _wait_until_listed(case, {case.directory, case.acl})
        yield case
    finally:
        case.peers.close()


def _assert_only_the_acl_is_listed(departure):
    member = departure.member
    assert departure.completed()
    _wait_until_listed(departure, {departure.acl})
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
