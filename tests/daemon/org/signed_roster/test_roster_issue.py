"""Which rows the managing device signs, and when, for a given roster content."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from mobe.core.app.application.netendpoints.reconciliation import roster_issue
from mobe.core.app.application.netendpoints.reconciliation.roster_content import (
    RosterContent,
    RosterDevice,
    RosterRow,
)
from tests.support.tailnet_membership import key, make_tailnet_service

from .roster_sidecar import RosterSidecar, public, signed_rosters, table

ROOT = "group-root"
ACTIVE, DEVICE_REMOVED, MEMBER_REMOVED = "active", "device-removed", "member-removed"


def device(name, uid="u.bob", *, invite="i-1", seat="held", spaces=(ROOT,), live=True, **fields):
    """One device as ``org_roster_devices`` reports it; a removed one has lost all but its node keys."""
    row = dict(
        v=1, org=ROOT, device=name, uid=uid if live else None,
        deviceUid=name.encode().hex().rjust(32, "0") if live else None,
        masterPublic=key("master-" + name), serverPublic=key("server-" + name),
        signingPublic=public(name) if live else None,
        spaces=tuple(sorted(spaces)) if live else (), state="active" if live else "removed",
    )
    return RosterDevice(RosterRow(**row | fields), invite if live else None, seat)


def gone(name, seat="held", **fields):
    return device(name, live=False, seat=seat, **fields)


@pytest.fixture
def network(tmp_path, monkeypatch):
    """``pass_with(devices)`` runs one cycle and returns the rows that it handed over."""
    sidecar, log, tables = RosterSidecar(ROOT), [], [table(ROOT)]
    service = make_tailnet_service(tmp_path, rpc=sidecar)
    app = SimpleNamespace(
        mobe_home=tmp_path, _tailnet_service=service,
        _log=lambda level, component, event, **fields: log.append((event, fields)),
    )
    service.status = lambda *_a, **_k: SimpleNamespace(tailnets=tuple(tables))
    rosters = signed_rosters(app)
    content = SimpleNamespace(value=None)
    clock = [0.0]

    def answer(_app, _root):
        if isinstance(content.value, Exception):
            raise content.value
        return content.value

    monkeypatch.setattr(roster_issue, "org_roster_devices", answer)

    def cycle():
        before = len(sidecar.puts)
        clock[0] += 31.0
        rosters.run(now=clock[0])
        given = [params["tailnetId"] for params in sidecar.puts[before:]]
        assert len(given) == len(set(given)), "one network was handed over twice in a cycle"
        return len(given)

    def pass_with(*devices, read=(ROOT,), deleted=()):
        content.value = RosterContent(tuple(devices), tuple(read), tuple(deleted))
        rows = sidecar.read()
        cycle()
        return {name: row for name, row in sidecar.read().items() if rows.get(name) != row}

    return SimpleNamespace(
        app=app, sidecar=sidecar, log=log, tables=tables, rosters=rosters, content=content, clock=clock,
        cycle=cycle, pass_with=pass_with, record=tmp_path / "state/org/signed-roster.json",
    )


def numbers(row):
    return row["state"], row["join"], row["n"]


def test_only_a_changed_device_is_signed_and_an_unchanged_list_is_not_handed_over(network):
    first = network.pass_with(device("a", invite=None), device("b"), device("c"))
    assert {name: numbers(row) for name, row in first.items()} == dict.fromkeys("abc", (ACTIVE, 1, 1))
    assert len(network.sidecar.puts) == 1
    assert network.pass_with(device("a", invite=None), device("b"), device("c")) == {}
    assert len(network.sidecar.puts) == 1
    changed = network.pass_with(device("a", invite=None), device("b", signingPublic=public("new")), device("c"))
    assert {name: numbers(row) for name, row in changed.items()} == {"b": (ACTIVE, 1, 2)}
    assert len(network.sidecar.puts[-1]["rows"]) == 1


def test_a_removed_device_keeps_its_account_and_keys(network):
    before = network.pass_with(device("b"))["b"]
    after = network.pass_with(gone("b", masterPublic=None, serverPublic=None))["b"]
    assert numbers(after) == (DEVICE_REMOVED, 1, 2)
    assert after["spaces"] == []
    for name in ("uid", "masterPublic", "serverPublic", "deviceUid", "signingPublic"):
        assert after[name] == before[name] is not None


def test_a_device_removed_before_the_list_existed_gets_a_row(network):
    row = network.pass_with(gone("b", masterPublic="", serverPublic=None))["b"]
    assert numbers(row) == (DEVICE_REMOVED, 1, 1)
    assert row["masterPublic"] is row["serverPublic"] is None


def test_an_unknown_seat_is_never_a_removal_and_takes_none_back(network):
    assert network.pass_with(device("b", seat="unknown"))["b"]["state"] == ACTIVE
    assert network.pass_with(device("b", seat="unknown")) == {}
    assert network.pass_with(device("b", seat="none"))["b"]["state"] == MEMBER_REMOVED
    assert network.pass_with(device("b", seat="unknown")) == {}
    assert network.pass_with(gone("b", seat="unknown")) == {}


def test_a_removed_person_covers_earlier_and_later_removed_devices(network):
    network.pass_with(device("b"), device("c"), device("d"), device("x", "u.eve"))
    assert set(network.pass_with(gone("b"), device("c"), device("d"), device("x", "u.eve"))) == {"b"}
    removed = network.pass_with(gone("b", "none"), device("c", seat="none"), gone("d", "unknown"), device("x", "u.eve"))
    assert {name: row["state"] for name, row in removed.items()} == dict.fromkeys("bcd", MEMBER_REMOVED)
    assert {row["uid"] for row in removed.values()} == {"u.bob"}
    assert network.pass_with(gone("b", "none"), gone("c", "none"), gone("d", "none"), device("x", "u.eve")) == {}


def test_a_removed_person_covers_a_row_that_is_not_in_the_content(network):
    network.pass_with(device("b"), device("c"), device("x", "u.eve"))
    removed = network.pass_with(device("b", seat="none"), device("x", "u.eve"))
    assert {name: numbers(row) for name, row in removed.items()} == dict.fromkeys("bc", (MEMBER_REMOVED, 1, 2))
    assert removed["c"]["spaces"] == []


@pytest.mark.parametrize("recorded", [True, False])
def test_a_removal_outside_the_content_that_was_not_handed_over_is_not_forgotten(network, recorded):
    network.pass_with(device("b"), device("c"))
    if not recorded:
        stored = json.loads(network.record.read_text())
        del stored[ROOT]["c"]
        network.record.write_text(json.dumps(stored))
    network.sidecar.failure = "MEMBERSHIP_STORE_INVALID"
    assert network.pass_with(device("b", seat="none")) == {}
    removed = network.pass_with(device("b"))
    assert {name: numbers(row) for name, row in removed.items()} == dict.fromkeys("bc", (MEMBER_REMOVED, 1, 2))
    assert removed["c"]["spaces"] == []
    assert json.loads(network.record.read_text())[ROOT]["c"] == ["i-1" if recorded else "", 1, MEMBER_REMOVED]
    assert network.pass_with(device("b"), device("c")) == {}


def test_an_account_that_still_has_a_seat_does_not_lose_its_other_devices(network):
    network.pass_with(device("b"), device("c"))
    assert set(network.pass_with(device("b", seat="none"), device("c"))) == {"b"}


def test_a_new_device_of_a_person_invited_again_is_removed_alone(network):
    network.pass_with(device("b"))
    network.pass_with(device("b", seat="none"))
    network.pass_with(gone("b"), device("e", invite="i-9"))
    removed = network.pass_with(gone("b"), gone("e"))
    assert {name: numbers(row) for name, row in removed.items()} == {"e": (DEVICE_REMOVED, 1, 2)}


def test_a_removed_row_takes_an_account_that_was_not_known_before(network):
    assert network.pass_with(device("b", None))["b"]["uid"] is None
    row = network.pass_with(device("b", seat="none"))["b"]
    assert (row["state"], row["uid"]) == (MEMBER_REMOVED, "u.bob")


def test_a_person_invited_again_returns_only_with_the_new_invitation(network):
    network.pass_with(device("b"), device("c"))
    network.pass_with(gone("b", "none"), device("c", seat="none"))
    assert network.pass_with(gone("b"), device("c")) == {}
    assert network.log[-1][0] == "org.signed_roster.not_admitted"
    back = network.pass_with(device("b", invite="i-2"), gone("c"))
    assert {name: numbers(row) for name, row in back.items()} == {"b": (ACTIVE, 2, 3)}
    assert network.pass_with(device("b", invite="i-2"), gone("c")) == {}
    assert network.sidecar.read()["c"]["state"] == MEMBER_REMOVED


def test_a_removed_device_returns_only_with_an_invitation_not_used_before(network):
    network.pass_with(device("b"))
    network.pass_with(gone("b"))
    assert network.pass_with(device("b")) == {}
    assert network.pass_with(device("b", invite=None)) == {}
    assert numbers(network.pass_with(device("b", invite="i-2"))["b"]) == (ACTIVE, 2, 3)


def test_a_device_known_only_as_removed_can_join(network):
    network.pass_with(gone("b"))
    assert numbers(network.pass_with(device("b"))["b"]) == (ACTIVE, 2, 2)


def test_an_unread_root_directory_postpones_an_admission(network):
    network.pass_with(device("b"))
    network.pass_with(gone("b"))
    assert network.pass_with(device("b", None, invite="i-2", spaces=()), read=()) == {}
    assert numbers(network.pass_with(device("b", invite="i-2"))["b"]) == (ACTIVE, 2, 3)


def test_an_admission_that_was_not_handed_over_waits_for_the_root_directory(network):
    network.pass_with(device("b"))
    network.pass_with(gone("b"))
    network.sidecar.failure = "MEMBERSHIP_STORE_INVALID"
    assert network.pass_with(device("b", invite="i-2")) == {}
    assert network.pass_with(device("b", None, invite="i-2", spaces=()), read=()) == {}
    row = network.pass_with(device("b", invite="i-2"))["b"]
    assert (numbers(row), row["uid"], row["spaces"]) == ((ACTIVE, 2, 3), "u.bob", [ROOT])


def test_a_first_row_waits_for_the_root_directory(network):
    assert network.pass_with(device("b", None, seat="unknown", spaces=()), read=()) == {}
    assert network.log == [("org.signed_roster.not_admitted", {"tailnetId": ROOT, "cause": ("b",)})]
    assert numbers(network.pass_with(device("b"))["b"]) == (ACTIVE, 1, 1)


@pytest.mark.parametrize("reason", ["failed", "unread"])
def test_an_invitation_replaced_before_it_was_used_raises_the_join_once(network, reason):
    network.pass_with(device("b"))
    network.pass_with(gone("b"))
    if reason == "failed":
        network.sidecar.failure = "MEMBERSHIP_STORE_INVALID"
        assert network.pass_with(device("b", invite="i-2")) == {}
    else:
        assert network.pass_with(device("b", None, invite="i-2", spaces=()), read=()) == {}
    assert numbers(network.pass_with(device("b", invite="i-3"))["b"]) == (ACTIVE, 2, 3)
    assert network.pass_with(device("b", invite="i-3")) == {}
    assert numbers(network.pass_with(device("b", invite="i-3", seat="none"))["b"]) == (MEMBER_REMOVED, 2, 4)
    assert network.pass_with(device("b", invite="i-3")) == {}


def test_a_removal_that_was_not_handed_over_is_not_forgotten(network):
    network.pass_with(device("b"))
    network.sidecar.failure = "MEMBERSHIP_STORE_INVALID"
    assert network.pass_with(device("b", seat="none")) == {}
    assert numbers(network.pass_with(device("b"))["b"]) == (MEMBER_REMOVED, 1, 2)


def test_a_failed_hand_over_leaves_the_invitation_unused(network):
    network.pass_with(device("b"))
    network.pass_with(gone("b"))
    network.sidecar.failure = "MEMBERSHIP_STORE_INVALID"
    assert network.pass_with(device("b", invite="i-2")) == {}
    assert numbers(network.pass_with(device("b", invite="i-2"))["b"]) == (ACTIVE, 2, 3)
    assert network.pass_with(device("b", invite="i-2")) == {}


def test_the_invitation_is_recorded_before_the_rows_go_over(network):
    network.pass_with(device("b"))
    network.pass_with(gone("b"))
    put, seen = network.sidecar.put, []
    network.sidecar.put = lambda params: seen.append(json.loads(network.record.read_text())) or put(params)
    network.pass_with(device("b", invite="i-2"))
    assert seen == [{ROOT: {"b": ["i-2", 2, ACTIVE]}}]


def test_without_an_invitation_record_a_removed_device_stays_removed(network):
    network.pass_with(device("a", invite=None), device("b"))
    network.pass_with(device("a", invite=None), gone("b"))
    network.record.unlink()
    assert network.pass_with(device("a", invite=None), device("b", invite="i-2")) == {}
    assert network.pass_with(device("a", invite=None), gone("b")) == {}
    assert numbers(network.pass_with(device("a", invite=None), device("b", invite="i-3"))["b"]) == (ACTIVE, 2, 3)


def test_after_a_lost_record_the_next_invitation_admits_without_another_removal(network):
    network.pass_with(device("b"))
    network.pass_with(gone("b"))
    network.record.unlink()
    for _ in range(2):
        assert network.pass_with(device("b", invite="i-2")) == {}
    assert network.log[-1] == ("org.signed_roster.not_admitted", {"tailnetId": ROOT, "cause": ("b",)})
    assert numbers(network.pass_with(device("b", invite="i-3"))["b"]) == (ACTIVE, 2, 3)
    assert network.pass_with(device("b", invite="i-3")) == {}


def test_after_a_lost_record_an_earlier_invitation_that_shows_up_later_admits_nothing(network):
    network.pass_with(device("b"))
    network.pass_with(gone("b"))
    network.record.unlink()
    assert network.pass_with(gone("b")) == {}
    assert network.pass_with(device("b")) == {}
    assert numbers(network.pass_with(device("b", invite="i-2"))["b"]) == (ACTIVE, 2, 3)


def test_a_lost_list_does_not_bring_a_removed_device_back(network):
    network.pass_with(device("b"), device("c"))
    network.pass_with(device("b", seat="none"), gone("c", "none"))
    network.sidecar.lose()
    back = network.pass_with(device("b"), gone("c"))
    assert {name: numbers(row) for name, row in back.items()} == dict.fromkeys("bc", (MEMBER_REMOVED, 1, 1))
    assert network.pass_with(device("b"), gone("c")) == {}


def test_a_lost_list_that_comes_back_keeps_every_removal(network):
    network.pass_with(device("b"), device("c"), device("d"), device("e", "u.eve"))
    network.pass_with(device("b"), gone("c"), gone("d"), device("e", "u.eve", seat="none"))
    now = (device("b"), gone("c"), device("d", invite="i-2"), device("e", "u.eve"))
    network.pass_with(*now)
    before = network.sidecar.read()
    assert {name: numbers(row) for name, row in before.items()} == {
        "b": (ACTIVE, 1, 1), "c": (DEVICE_REMOVED, 1, 2), "d": (ACTIVE, 2, 3), "e": (MEMBER_REMOVED, 1, 2),
    }
    kept = network.sidecar.lose()
    assert {row["n"] for row in network.pass_with(*now).values()} == {1}
    network.sidecar.receive(kept)
    for _ in range(3):
        assert network.pass_with(*now) == {}
    after = network.sidecar.read()
    assert {name: numbers(row) for name, row in after.items()} == {name: numbers(row) for name, row in before.items()}


def test_after_a_lost_list_an_old_removed_row_does_not_shut_out_a_readmitted_device(network):
    network.pass_with(device("b"), device("c"))
    network.pass_with(gone("b"), gone("c"))
    old = dict(network.sidecar.rows)
    network.pass_with(device("b", invite="i-2"), gone("c"))
    network.pass_with(gone("b"), gone("c"))
    network.pass_with(device("b", invite="i-3"), gone("c"))
    network.sidecar.lose()
    now = (device("b", invite="i-3"), device("c", invite="i-9"))
    back = network.pass_with(*now)
    assert {name: numbers(row) for name, row in back.items()} == {"b": (ACTIVE, 3, 1), "c": (ACTIVE, 2, 1)}
    network.sidecar.receive(old)
    assert network.pass_with(*now) == {}
    assert network.sidecar.read() == back


@pytest.mark.parametrize("damaged", [
    b"{", b"\xff", b"[]", b'{"group-root": []}', b'{"group-root": {"b": ["i-1", 1]}}',
    b'{"group-root": {"b": ["i-1", 0, "active"]}}', b'{"group-root": {"b": ["i-1", 1, "removed"]}}',
])
def test_a_damaged_record_stops_the_signing_and_nothing_else(network, damaged):
    network.pass_with(device("b"), device("c"))
    network.pass_with(gone("b"), device("c"))
    network.record.write_bytes(damaged)
    network.sidecar.memberships.add("group-other")
    network.tables.append(table("group-other", "member"))
    puts = len(network.sidecar.puts)
    for _ in range(3):
        assert network.pass_with(device("b", invite="i-2"), gone("c")) == {}
    assert [params["tailnetId"] for params in network.sidecar.puts[puts:]] == ["group-other"] * 3
    assert [event for event, _ in network.log] == ["org.signed_roster.failed"]
    assert network.record.read_bytes() == damaged
    network.record.unlink()
    assert set(network.pass_with(device("b", invite="i-2"), gone("c"))) == {"c"}
    assert [params["tailnetId"] for params in network.sidecar.puts[puts + 3:]] == [ROOT, "group-other"]


def test_the_record_holds_only_the_invitation_the_join_and_the_state(network):
    network.pass_with(device("a", invite=None), device("b"))
    assert json.loads(network.record.read_text()) == {ROOT: {"a": [None, 1, ACTIVE], "b": ["i-1", 1, ACTIVE]}}


def test_unread_spaces_and_an_unread_account_keep_the_old_answer(network):
    network.pass_with(device("b", spaces=(ROOT, "s-1", "s-2", "s-3")), read=(ROOT, "s-1", "s-2", "s-3"))
    row = network.pass_with(device("b", None, spaces=()), read=("s-1",), deleted=("s-2",))["b"]
    assert (row["uid"], row["spaces"]) == ("u.bob", sorted([ROOT, "s-3"]))
    row = network.pass_with(device("b", None, spaces=()), read=(ROOT, "s-3"))["b"]
    assert (row["uid"], row["spaces"]) == (None, [])


def test_after_a_new_pinning_every_row_is_signed_again_in_one_request(network):
    network.pass_with(device("a", invite=None), device("b"), device("c"))
    network.pass_with(device("a", invite=None), device("b"), gone("c"))
    network.rosters.test_key.label = "owner-2"
    network.sidecar.repin()
    again = network.pass_with(device("a", invite=None))
    assert {name: numbers(row) for name, row in again.items()} == {
        "a": (ACTIVE, 1, 2), "b": (ACTIVE, 1, 2), "c": (DEVICE_REMOVED, 1, 3),
    }
    assert {row["signer"] for row in again.values()} == {public("owner-2")}
    assert again["c"]["masterPublic"] == key("master-c")


def test_a_new_pinning_with_the_same_key_hands_the_key_over(network):
    network.pass_with(device("b"))
    network.sidecar.repin()
    assert network.pass_with(device("b")) == {}
    assert network.sidecar.signer == public("owner-1")


def test_a_new_pinning_with_one_row_that_cannot_be_encoded_hands_nothing_over(network):
    network.pass_with(device("a", invite=None), device("b"))
    before = network.sidecar.read()
    network.rosters.test_key.label = "owner-2"
    network.sidecar.repin()
    assert network.pass_with(device("a", invite=None), device("b", deviceUid="not-hex")) == {}
    assert (network.sidecar.signer, network.sidecar.read()) == (None, before)
    assert network.log[-1][0] == "org.signed_roster.failed"


def test_a_changed_key_without_a_new_pinning_signs_nothing_and_is_logged_once(network):
    network.pass_with(device("b"))
    network.rosters.test_key.label = "owner-2"
    for _ in range(3):
        assert network.pass_with(gone("b")) == {}
    assert len(network.sidecar.puts) == 1
    assert [event for event, _ in network.log] == ["org.signed_roster.signing_key_changed"]


def test_a_long_list_goes_over_in_several_cycles(network, monkeypatch):
    monkeypatch.setattr(roster_issue, "_REQUEST_BYTES", 1500)
    devices = [device(name) for name in "abcde"]
    counts = [len(network.pass_with(*devices)) for _ in range(6)]
    assert counts[0] in (1, 2, 3) and sum(counts) == 5 and counts[-1] == 0
    assert {numbers(row) for row in network.sidecar.read().values()} == {(ACTIVE, 1, 1)}
    network.rosters.test_key.label = "owner-2"
    network.sidecar.repin()
    assert network.pass_with(*devices) == {}
    assert network.log[-1][0] == "org.signed_roster.failed"


def test_one_row_that_cannot_be_encoded_does_not_stop_the_others(network):
    rows = network.pass_with(device("a", deviceUid="not-hex"), device("b"))
    assert set(rows) == {"b"}
    assert network.log[0] == ("org.signed_roster.row_invalid", {"tailnetId": ROOT, "cause": "a"})


def test_a_member_takes_part_while_the_sidecar_has_no_list(network):
    network.tables[:] = [table(ROOT, "member")]
    network.content.value = AssertionError("a member does not read the content")
    assert [network.cycle() for _ in range(2)] == [1, 1]
    assert network.sidecar.calls[:2] == [
        ("signed-roster-get", {"tailnetId": ROOT}), ("signed-roster-put", {"tailnetId": ROOT, "rows": []}),
    ]
    network.sidecar.signer = public("owner-1")
    assert [network.cycle() for _ in range(2)] == [0, 0]
    network.sidecar.lose()
    assert network.cycle() == 1
    assert network.log == []


def test_a_member_that_still_has_rows_takes_part_already(network):
    network.pass_with(device("b"))
    network.sidecar.repin()
    network.tables[:] = [table(ROOT, "member")]
    assert network.cycle() == 0


@pytest.mark.parametrize("change", [{"revision": 2}, {"authority_device_ids": ("a",)}])
def test_with_several_managing_devices_none_signs_until_the_tables_change(network, change):
    network.content.value = RosterContent((device("b"),), (ROOT,), ())
    network.sidecar.several = True
    network.tables[0].authority_device_ids = ("a", "b")
    assert [network.cycle() for _ in range(3)] == [1, 0, 0]
    assert (network.log, network.sidecar.read()) == ([], {})
    network.sidecar.several = False
    vars(network.tables[0]).update(change)
    assert network.cycle() == 1
    assert set(network.sidecar.read()) == {"b"}


def test_with_several_managing_devices_a_member_takes_part(network):
    network.tables[:] = [table(ROOT, "member")]
    network.sidecar.several = True
    assert network.cycle() == 1
    assert (network.log, network.rosters._refused) == ([], {})


def test_a_removed_row_outside_the_content_is_not_made_again_but_comes_back(network):
    network.pass_with(device("b"), device("c"))
    network.pass_with(device("b"), gone("c"))
    assert network.pass_with(device("b")) == {}
    kept = network.sidecar.lose()
    assert set(network.pass_with(device("b"))) == {"b"}
    network.sidecar.receive(kept)
    assert network.pass_with(device("b")) == {}
    assert numbers(network.sidecar.read()["c"]) == (DEVICE_REMOVED, 1, 2)


def test_a_failure_is_logged_once_and_ends_nothing_else(network):
    network.content.value = OSError("unreadable")
    network.cycle()
    network.cycle()
    assert [event for event, _ in network.log] == ["org.signed_roster.failed"]
    assert network.pass_with(device("b"))


def test_a_closed_or_unready_network_and_an_early_call_do_nothing(network):
    network.content.value = RosterContent((device("b"),), (ROOT,), ())
    network.tables[0].member_ready = False
    network.cycle()
    network.tables[0].member_ready, network.tables[0].closed = True, True
    network.cycle()
    network.tables[0].closed = False
    network.rosters.run(now=network.clock[0] + 1.0)
    assert network.sidecar.calls == []
    assert network.cycle() == 1


@pytest.mark.parametrize("change", [{"digest": "other"}, {"signer": public("owner-2")}, {"next": "a"}, {"rows": None}])
def test_a_list_that_changes_or_breaks_between_pages_is_not_used(network, change):
    network.pass_with(device("a"), device("b"), device("c"))
    get = network.sidecar.get
    network.sidecar.get = lambda params: get(params) | (change if "after" in params else {})
    network.pass_with(gone("a"), gone("b"), gone("c"))
    assert {row["state"] for row in network.sidecar.read().values()} == {ACTIVE}
    assert network.log[-1][0] == "org.signed_roster.failed"
