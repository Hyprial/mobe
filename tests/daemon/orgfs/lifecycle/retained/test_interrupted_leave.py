"""An interrupted leave checks for other users before it finishes the permission space.

Tests named ``test_control_*`` also pass without the change.
"""

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from tests.daemon.orgfs.lifecycle.retained.support import OTHERS
from tests.daemon.orgfs.runtime_state.support import snapshot


@pytest.mark.parametrize("kind", OTHERS)
@pytest.mark.parametrize("moment", ["before-record", "prepared"])
def test_start_keeps_an_acl_that_another_space_may_use(departure, monkeypatch, moment, kind):
    departure.interrupt(monkeypatch, moment)
    other = departure.add_other(kind)
    departure.member.close()
    before = snapshot(departure.path(other))
    departure.assert_kept_over_starts(monkeypatch, [("warn", "acl-retained", departure.acl, OTHERS[kind])])
    if kind != "loaded":
        assert snapshot(departure.path(other)) == before


@pytest.mark.parametrize("kind", OTHERS)
def test_repeated_leave_keeps_a_closed_acl_for_the_next_start(departure, monkeypatch, kind):
    departure.interrupt(monkeypatch, "prepared-and-closed")
    departure.add_other(kind)
    before, record = snapshot(departure.path(departure.acl)), departure.record_path.read_bytes()
    lines = departure.listen()
    for _ in range(2):
        with pytest.raises(OrgFsError) as error:
            departure.leave()
        assert error.value.code == "space-purge-refused"
        assert error.value.details["reason"] == OTHERS[kind]
        assert not departure.completed()
        assert departure.record_path.read_bytes() == record
        assert snapshot(departure.path(departure.acl)) == before
    assert lines.seen == []
    departure.member.close()
    departure.assert_kept_over_starts(monkeypatch, [("warn", "acl-retained", departure.acl, OTHERS[kind])])


@pytest.mark.parametrize("kind", OTHERS)
@pytest.mark.parametrize("restart", [False, True], ids=["same-run", "next-start"])
def test_started_deletion_goes_on_with_one_warning(departure, monkeypatch, restart, kind):
    departure.interrupt(monkeypatch, "detached")
    other = departure.add_other(kind)
    warned = [("warn", "acl-deletion-continued", departure.acl, OTHERS[kind])]
    if restart:
        departure.member.close()
        with departure.daemon(monkeypatch) as (_runtime, lines):
            assert lines.seen == warned
    else:
        lines = departure.listen()
        departure.leave()
        assert lines.seen == warned
    assert departure.completed()
    assert not departure.path(departure.acl).exists() and not departure.record_path.exists()
    assert departure.path(other).is_dir()


@pytest.mark.parametrize("moment", ["before-record", "prepared", "detached"])
def test_control_start_finishes_the_deletion_without_another_user(departure, monkeypatch, moment):
    departure.interrupt(monkeypatch, moment)
    departure.member.close()
    for _ in range(2):
        with departure.daemon(monkeypatch) as (_runtime, lines):
            assert lines.seen == []
        assert departure.completed()
        assert not departure.path(departure.acl).exists() and not departure.record_path.exists()
