"""What each of several managing devices signs, confirms and reports to the owner.

``cycle`` puts the rows of both managing devices, ``MANAGERS``, before the given devices.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.app.application.netendpoints.reconciliation import roster_issue
from mobe.core.app.application.netendpoints.reconciliation.roster_content import RosterContent
from mobe.core.domain.cells.kinds.org.network import ipc
from mobe.core.domain.cells.kinds.org.network.request.operations import account_invite
from mobe.core.edge.api.request_catalog.org.examples import ORG_REQUEST_EXAMPLES
from mobe.core.edge.api.request_catalog.org.management_examples import ORG_MANAGEMENT_EXAMPLES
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
        self.label = label
        self.restart()

    def restart(self):
        self.rosters = signed_rosters(self.app, self.label)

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


@pytest.fixture
def disagreeing(settled):
    """The spaces of ``x`` differ between the two devices, and the first one has signed its own again."""
    first, second = settled
    for _ in range(4):
        second.cycle(device("x", spaces=()))
        first.takes(second)
        first.cycle(device("x"))
        second.takes(first)
    return settled


def test_two_devices_with_different_content_come_to_rest(disagreeing):
    first, second = disagreeing
    assert numbers(first.sidecar.read()["x"]) == (ACTIVE, 1, 3)
    assert first.sidecar.rows == second.sidecar.rows
    assert first.sidecar.read()["x"]["spaces"] == [ROOT]


def test_a_restart_costs_one_more_signing_and_then_the_numbers_stop(disagreeing):
    first, second = disagreeing
    for number in (5, 7):
        first.restart()
        second.restart()
        for _ in range(4):
            second.cycle(device("x", spaces=()))
            first.takes(second)
            first.cycle(device("x"))
            second.takes(first)
        assert numbers(first.sidecar.read()["x"]) == (ACTIVE, 1, number)
        assert first.sidecar.rows == second.sidecar.rows


def test_the_second_signs_again_when_its_own_content_changes(disagreeing):
    first, second = disagreeing
    assert set(second.cycle(device("x", spaces=("group-other",)))) == {"x"}
    first.takes(second)
    first.cycle(device("x"))
    second.takes(first)
    assert second.cycle(device("x", spaces=("group-other",))) == {}
    assert second.cycle(device("x")) == {}
    assert set(second.cycle(device("x", spaces=("group-other",)))) == {"x"}


def test_the_second_signs_every_change_while_the_first_is_away(disagreeing):
    _, second = disagreeing
    for key in map(public, ("key-1", "key-2", "key-1")):
        assert second.cycle(device("x", signingPublic=key))["x"]["signingPublic"] == key
        assert second.cycle(device("x", signingPublic=key)) == {}
    assert second.cycle(gone("x"))["x"]["state"] == DEVICE_REMOVED
    assert numbers(second.cycle(device("x", invite="i-2", spaces=()))["x"])[:2] == (ACTIVE, 2)


def test_a_change_that_did_not_count_is_signed_again(disagreeing):
    _, second = disagreeing
    assert second.cycle(device("x", spaces=())) == {}
    second.sidecar.voided = ["x"]
    assert set(second.cycle(device("x", spaces=()))) == {"x"}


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


def test_a_removal_that_only_others_hold_is_named_with_its_signer(settled):
    first, _ = settled
    first.sidecar.held = [{"deviceId": "x", "signedBy": "b"}]
    assert first.cycle(device("x")) == {}
    assert first.reasons == {"removed-elsewhere": ("x（由 b 移除）",)}
    (text,) = first.rosters.notices(ROOT)
    for part in (
        "设备 x（由 b 移除）", "已经不是管理设备", "mobe org remove ", "请保留它上面的数据",
        "DEVICE_NOT_FOUND", "mobe org authority ", "--add",
    ):
        assert part in text
    first.sidecar.held = []
    first.cycle(device("x"))
    assert first.reasons == {}


def test_the_device_that_removed_another_says_so_again_when_it_manages_again(settled):
    first, second = settled
    removal = second.cycle(gone("x"))["x"]
    second.manage("a")
    second.table.role = "member"
    second.sidecar.rows = dict(first.sidecar.rows)
    assert second.cycle() == {}
    second.manage("a", "b")
    second.table.role = "authority"
    assert numbers(second.cycle()["x"])[:2] == numbers(removal)[:2] == (DEVICE_REMOVED, 1)
    first.takes(second)
    row = first.cycle()["x"]
    assert (numbers(row)[:2], row["signer"]) == ((DEVICE_REMOVED, 1), FIRST)


def test_with_several_managing_devices_a_member_takes_part(pair):
    member, _ = pair
    member.table.role = "member"
    assert member.cycle() == {}
    assert member.sidecar.puts == [{"tailnetId": ROOT, "rows": []}]
    assert (member.log, member.rosters._refused) == ([], {})


def _asks_again(settled):
    """``x`` was removed by the first and is still in the table of the second."""
    first, second = settled
    first.cycle(gone("x"))
    second.takes(first)
    second.cycle(device("x"))
    return second


def test_a_notice_names_the_organization_the_device_the_reason_and_the_next_step(settled):
    second = _asks_again(settled)
    second.app._orgfs_runtime = SimpleNamespace(
        facade=SimpleNamespace(space_meta=lambda space: {"orgName": "研究组"} if space == ROOT else {}),
    )
    (text,) = second.rosters.notices(ROOT)
    for part in ("研究组", "设备 x ", "已被另一台管理设备移除", "mobe org remove ", "--device", "请保留它上面的数据"):
        assert part in text
    assert text.index("也移除一次") < text.index("误移除") < text.index("新的数据目录") < text.index("没有原来的 Agent 和历史")
    assert second.rosters.notices() == [text]
    assert second.rosters.notices("group-other") == []


@pytest.mark.parametrize(("reason", "parts"), [
    ("redo", ("y、z", "没有生效", "空间", "还没送到第一台，这台电脑就不再是管理设备了", "重新做一次")),
    ("signing-key-unavailable", ("取不到", "签名公钥", "mobe user key status")),
    ("signing-key-changed", ("签名公钥", "mobe org repin --help")),
    ("first-device-needed", ("第一台管理设备",)),
    ("not-confirmed", ("同一个账号",)),
])
def test_every_reason_has_a_notice(settled, reason, parts):
    _, second = settled
    second.rosters._shown = {ROOT: {reason: ("y", "z")}}
    (text,) = second.rosters.notices()
    assert ROOT in text
    for part in parts:
        assert part in text


def test_reasons_stay_readable_during_a_cycle_and_end_with_the_network(settled, monkeypatch):
    second, seen = _asks_again(settled), []
    service = second.app._tailnet_service
    read = service.read_signed_roster

    def reading(*args):
        view = read(*args)
        seen.append(second.reasons)
        return view

    monkeypatch.setattr(service, "read_signed_roster", reading, raising=False)
    monkeypatch.setattr(roster_issue, "org_roster_devices", lambda *_: seen.append(second.reasons) or second.content)
    second.cycle(device("x"))
    assert seen == [{"invite-again": ("x",)}] * 2
    second.table.closed = True
    second.cycle(device("x"))
    assert (second.reasons, second.rosters.notices()) == ({}, [])


@pytest.fixture
def commands(settled, monkeypatch):
    """Answer ``org.invite`` and ``org.network`` at the second managing device."""
    second = _asks_again(settled)
    service = SimpleNamespace(
        _resolve_membership_target=lambda org: SimpleNamespace(tailnet_id=ROOT),
        network=lambda org=None: dict(network),
    )
    examples = {
        case_set.method: case_set.cases[0].result for case_set in (*ORG_REQUEST_EXAMPLES, *ORG_MANAGEMENT_EXAMPLES)
        if case_set.method in ("org.invite", "org.network")
    }
    network = examples["org.network"]
    monkeypatch.setattr(ipc, "_request_service", lambda _app: service)
    monkeypatch.setattr(ipc, "_org_actors", lambda _app: SimpleNamespace(read_network=service.network))
    monkeypatch.setattr(account_invite, "issue_for_account", lambda _app, _org: dict(examples["org.invite"]))
    monkeypatch.setattr(ipc, "_access_changed", lambda _app, _reason, result, **_fields: result)

    def ask(name):
        answer = {"org.invite": ipc.ipc_org_invite, "org.network": ipc.ipc_org_network}[name]
        return answer(second.app, {"org": "org-x"} | ({"verifyAccount": True} if name == "org.invite" else {}))

    return SimpleNamespace(second=second, service=service, examples=examples, ask=ask)


@pytest.mark.parametrize("name", ["org.invite", "org.network"])
def test_the_answer_of_the_command_carries_the_notices(commands, name):
    rosters = commands.second.app._signed_roster = commands.second.rosters
    assert commands.ask(name) == commands.examples[name] | {"notices": rosters.notices(ROOT)}
    rosters._shown = {}
    assert commands.ask(name) == commands.examples[name]


@pytest.mark.parametrize("name", ["org.invite", "org.network"])
def test_the_answer_is_unchanged_without_the_signed_list(commands, name):
    assert commands.ask(name) == commands.examples[name]


def test_an_invitation_is_returned_when_the_notices_cannot_be_read(commands):
    commands.second.app._signed_roster = commands.second.rosters
    commands.second.log.clear()

    def fail(_org):
        raise RuntimeError

    commands.service._resolve_membership_target = fail
    assert commands.ask("org.invite") == commands.examples["org.invite"]
    assert commands.second.log == [("org.notices.failed", "RuntimeError")]
