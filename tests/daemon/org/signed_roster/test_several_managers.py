"""What each of several managing devices signs, confirms and reports to the owner.

``cycle`` puts the rows of both managing devices, ``MANAGERS``, before the given devices.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.app.application.netendpoints.reconciliation import roster_issue
from mobe.core.app.application.netendpoints.reconciliation.roster_content import RosterContent
from tests.support.tailnet_membership import make_tailnet_service

from .roster_sidecar import RosterSidecar, public, signed_rosters, table
from .test_roster_issue import ACTIVE, DEVICE_REMOVED, ROOT, device, gone, numbers

FIRST, SECOND = public("owner-1"), public("owner-2")
MANAGERS = (
    device("a", "u.owner", invite=None, signingPublic=FIRST),
    device("b", "u.owner", invite="i-b", signingPublic=SECOND),
)


class Manager:
    """One managing device with its own device table; ``b`` signs with ``owner-2``."""

    def __init__(self, home, name, label):
        home.mkdir()
        self.name, self.sidecar, self.log, self.now = name, RosterSidecar(ROOT), [], 0.0
        self.sidecar.device, self.table = name, table(ROOT, device=name)
        self.manage("a", "b")
        service = make_tailnet_service(home, rpc=self.sidecar)
        service.status = lambda *_a, **_k: SimpleNamespace(tailnets=(self.table,))
        self.app = SimpleNamespace(
            mobe_home=home, _tailnet_service=service, manager=self,
            _log=lambda level, component, event, **fields: self.log.append((event, fields["cause"])),
        )
        self.rosters = signed_rosters(self.app, label)

    def manage(self, *devices):
        self.sidecar.managers = self.table.authority_device_ids = devices

    def cycle(self, *devices):
        """Run one cycle and return the rows that changed, by device."""
        self.content, before = RosterContent((*MANAGERS, *devices), (ROOT,), ()), self.sidecar.read()
        self.now += 31.0
        self.rosters.run(now=self.now)
        return {name: row for name, row in self.sidecar.read().items() if before.get(name) != row}

    def takes(self, other):
        """Exchange as after a complete pull from ``other``."""
        mine, theirs = self.sidecar, other.sidecar
        mine.signer, mine.source, mine.changes = theirs.signer, theirs.source, list(theirs.changes)
        mine.receive(theirs.rows)

    @property
    def reasons(self):
        return self.rosters.reasons(ROOT)


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.setattr(roster_issue, "org_roster_devices", lambda app, _root: app.manager.content)
    return Manager(tmp_path / "a", "a", "owner-1"), Manager(tmp_path / "b", "b", "owner-2")


@pytest.fixture
def settled(pair):
    first, second = pair
    first.cycle(device("x"))
    second.takes(first)
    return pair


def test_the_first_device_begins_and_confirms_the_other(pair):
    first, second = pair
    assert second.cycle(device("x")) == {}
    assert second.sidecar.puts == [{"tailnetId": ROOT, "rows": []}]
    rows = first.cycle(device("x"))
    assert set(rows) == {"a", "b", "x"} and {row["signer"] for row in rows.values()} == {FIRST}
    assert first.sidecar.puts[0]["first"] is True
    assert first.sidecar.confirmed() == {"b": SECOND}
    assert first.cycle(device("x")) == {} and len(first.sidecar.puts) == 1
    second.takes(first)
    assert second.cycle(device("x")) == {} and len(second.sidecar.puts) == 1
    assert (first.reasons, second.reasons, first.log, second.log) == ({}, {}, [], [])


def test_nobody_begins_or_signs_before_the_others_were_asked(pair):
    first, second = pair
    first.sidecar.waiting = True
    assert first.cycle(device("x")) == {}
    assert first.sidecar.puts == [{"tailnetId": ROOT, "rows": []}]
    first.sidecar.waiting = False
    assert set(first.cycle(device("x"))) == {"a", "b", "x"}
    second.takes(first)
    second.sidecar.waiting = True
    assert second.cycle(device("x"), device("y")) == {}
    second.sidecar.waiting = False
    assert set(second.cycle(device("x"), device("y"))) == {"y"}


def test_the_second_signs_its_own_changes_and_the_first_signs_them_again(settled):
    first, second = settled
    rows = second.cycle(gone("x"), device("y", "u.eve"))
    assert {name: (row["state"], row["signer"]) for name, row in rows.items()} == {
        "x": (DEVICE_REMOVED, SECOND), "y": (ACTIVE, SECOND),
    }
    first.takes(second)
    again = first.cycle(device("x"))
    assert {name: (row["state"], row["signer"]) for name, row in again.items()} == {
        "x": (DEVICE_REMOVED, FIRST), "y": (ACTIVE, FIRST),
    }
    assert again["y"]["uid"] == "u.eve"
    second.takes(first)
    assert second.cycle(gone("x"), device("y", "u.eve")) == {}
    assert first.cycle(device("x")) == {}


def test_a_row_of_a_managing_device_waits_for_the_first(settled, monkeypatch):
    first, second = settled
    monkeypatch.setitem(globals(), "MANAGERS", (
        MANAGERS[0], device("b", "u.owner", invite="i-b", signingPublic=SECOND, spaces=()),
    ))
    assert second.cycle(device("x")) == {}
    assert second.sidecar.puts == []
    assert second.reasons == {"first-device-needed": ("b",)}
    assert second.log == [("org.signed_roster.first_device_needed", ("b",))]
    assert set(first.cycle(device("x"))) == {"b"}


def test_the_removal_of_a_managing_device_waits_for_the_first(pair, monkeypatch):
    first, second = pair
    third = device("c", "u.owner", invite="i-c", signingPublic=public("owner-3"))
    monkeypatch.setitem(globals(), "MANAGERS", (*MANAGERS, third))
    for each in pair:
        each.manage("a", "b", "c")
    first.cycle(device("x"))
    second.takes(first)
    assert second.sidecar.confirmed() == {"b": SECOND, "c": public("owner-3")}
    monkeypatch.setitem(globals(), "MANAGERS", (*MANAGERS[:2], gone("c")))
    for each in pair:
        each.manage("a", "b")
    assert set(second.cycle(device("x"), device("y"))) == {"y"}
    assert second.reasons == {"first-device-needed": ("c",)}
    first.takes(second)
    assert first.cycle(device("x"))["c"]["state"] == DEVICE_REMOVED


def test_the_next_device_takes_over_when_the_first_no_longer_manages(settled, monkeypatch):
    _, second = settled
    third = device("c", "u.owner", invite="i-c", signingPublic=public("owner-3"))
    monkeypatch.setitem(globals(), "MANAGERS", (gone("a"), MANAGERS[1], third))
    second.manage("b", "c")
    second.sidecar.signer, second.sidecar.source, second.sidecar.changes = None, "", []
    second.rosters._first = lambda _root: "b"
    rows = second.cycle(device("x"))
    assert {name: (row["state"], row["signer"]) for name, row in rows.items()} == {
        "a": (DEVICE_REMOVED, SECOND), "b": (ACTIVE, SECOND), "c": (ACTIVE, SECOND), "x": (ACTIVE, SECOND),
    }
    assert second.sidecar.confirmed() == {"c": public("owner-3")}


def test_a_device_with_another_account_is_not_confirmed(pair, monkeypatch):
    first, second = pair
    monkeypatch.setitem(globals(), "MANAGERS", (MANAGERS[0], device("b", "u.other", signingPublic=SECOND)))
    first.cycle()
    assert first.sidecar.confirmed() == {}
    assert first.reasons == {"not-confirmed": ("b",)}
    second.takes(first)
    assert second.cycle(device("y")) == {}
    assert second.reasons == {"not-confirmed": ("b",)}
    assert second.sidecar.puts == []


def test_a_new_key_of_the_second_is_confirmed(settled, monkeypatch):
    first, second = settled
    monkeypatch.setitem(globals(), "MANAGERS", (
        MANAGERS[0], device("b", "u.owner", invite="i-b", signingPublic=public("owner-3")),
    ))
    second.rosters.test_key.label = "owner-3"
    assert second.cycle(device("x"), device("y")) == {}
    assert set(first.cycle(device("x"))) == {"b"}
    assert first.sidecar.confirmed() == {"b": public("owner-3")}
    second.takes(first)
    assert set(second.cycle(device("x"), device("y"))) == {"y"}


def test_a_changed_key_of_the_first_signs_nothing_and_says_why(settled):
    first, _ = settled
    first.rosters.test_key.label = "owner-3"
    assert first.cycle(gone("x")) == {}
    assert first.reasons == {"signing-key-changed": ("a",)}


def test_a_signing_key_that_cannot_be_had_is_a_reason_and_signs_nothing(settled):
    first, _ = settled
    signer = first.rosters._signer

    def fail():
        raise OSError("no key")

    first.rosters._signer = fail
    assert first.cycle(gone("x")) == {}
    assert first.reasons == {"signing-key-unavailable": ("a",)}
    assert first.log == [("org.signed_roster.failed", "OSError")]
    first.rosters._signer = signer
    assert set(first.cycle(gone("x"))) == {"x"}
    assert first.reasons == {}


def test_the_removal_of_a_signer_goes_after_the_rows_that_it_signed(settled, monkeypatch):
    first, second = settled
    second.cycle(device("x"), device("y"), device("z"))
    first.takes(second)
    monkeypatch.setitem(globals(), "MANAGERS", (MANAGERS[0], gone("b")))
    changed = list(first.cycle(device("x")))
    order = [row["device"] for row in map(first.sidecar.changed, first.sidecar.puts[-1]["rows"])]
    assert sorted(changed) == ["b", "y", "z"] and order == ["y", "z", "b"]


def test_an_old_removal_does_not_end_a_later_admission_by_another_device(settled):
    first, second = settled
    first.cycle(gone("x"))
    second.takes(first)
    assert second.cycle(device("x")) == {}
    assert numbers(second.cycle(device("x", invite="i-2"))["x"])[:2] == (ACTIVE, 2)
    first.takes(second)
    row = first.cycle(gone("x"))["x"]
    assert (numbers(row)[:2], row["signer"]) == ((ACTIVE, 2), FIRST)


def test_a_person_removed_elsewhere_needs_a_new_invitation_and_the_reason_is_given(settled):
    first, second = settled
    first.cycle(gone("x"))
    second.takes(first)
    assert second.cycle(device("x")) == {}
    assert second.reasons == {"invite-again": ("x",)}
    assert set(second.cycle(device("x", invite="i-2"))) == {"x"}
    assert second.reasons == {}


@pytest.mark.parametrize("role", ["authority", "member"])
def test_changes_that_did_not_count_are_named_until_they_are_done_again(settled, role):
    _, second = settled
    second.table.role, second.sidecar.voided = role, ["z", "y"]
    for _ in range(2):
        second.cycle(device("x"))
        assert second.reasons == {"redo": ("y", "z")}
    assert second.log == [("org.signed_roster.redo", ("y", "z"))]
    second.sidecar.voided = []
    second.cycle(device("x"))
    assert second.reasons == {}


def test_with_several_managing_devices_a_member_takes_part(pair):
    member, _ = pair
    member.table.role = "member"
    assert member.cycle() == {}
    assert member.sidecar.puts == [{"tailnetId": ROOT, "rows": []}]
    assert (member.log, member.rosters._refused) == ([], {})
