"""Turn the organisations of this device into confirmed rosters and reasons."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.app.composition import device_move
from mobe.core.runtime.ports.interface import MoveRefusal, MoveRefused

from .support import ALICE, DESKTOP, LAPTOP, KeyBox, roster, row


@pytest.fixture
def app(monkeypatch, tmp_path):
    answers: dict[str, object] = {"one": roster("one")}

    def read(_app, _fs, space, *, errors):
        answer = answers[space]
        if isinstance(answer, str):
            errors.add(answer)
            return None
        return answer

    monkeypatch.setattr(device_move, "verified_roster", read)
    facade = SimpleNamespace(
        spaces=lambda: [SimpleNamespace(name=f"group-{space}", space_id=space) for space in answers]
        + [SimpleNamespace(name="notes", space_id="notes")]
    )
    gone = SimpleNamespace(device_id="old", state="tombstone")
    active = SimpleNamespace(device_id=DESKTOP, state="active")
    tables = (
        SimpleNamespace(tailnet_id="net", members=(gone, active)),
        SimpleNamespace(tailnet_id="other", members=(SimpleNamespace(device_id="elsewhere", state="tombstone"),)),
    )
    return SimpleNamespace(
        answers=answers, node_id=LAPTOP, mobe_home=tmp_path, _device_keys=KeyBox(),
        _bound_inbox_uid=lambda: ALICE,
        _require_orgfs_runtime=lambda: SimpleNamespace(facade=facade),
        _tailnet_service=SimpleNamespace(status=lambda _selection: SimpleNamespace(tailnets=tables)),
    )


def reason(app, target: str) -> MoveRefusal:
    with pytest.raises(MoveRefused) as caught:
        device_move.compose_device_moves(app).check(target)
    return caught.value.reason


def test_confirmed_device_and_removed_device(app) -> None:
    assert device_move.compose_device_moves(app).check(DESKTOP).space_id == "one"
    assert reason(app, "old") is MoveRefusal.DEVICE_REMOVED
    assert reason(app, "elsewhere") is MoveRefusal.NOT_YOUR_DEVICE


def test_not_signed_in(app) -> None:
    app._bound_inbox_uid = lambda: None
    assert reason(app, DESKTOP) is MoveRefusal.NOT_SIGNED_IN


def test_no_organisation(app) -> None:
    app.answers.clear()
    assert reason(app, DESKTOP) is MoveRefusal.NO_ORGANISATION
    app.answers["one"] = "MEMBER_REVOKED"
    assert reason(app, DESKTOP) is MoveRefusal.NO_ORGANISATION


def test_left_organisation_is_not_asked(app, monkeypatch) -> None:
    monkeypatch.setattr(device_move, "read_left_orgs", lambda _home: ["group-one"])
    assert reason(app, DESKTOP) is MoveRefusal.NO_ORGANISATION


@pytest.mark.parametrize("code", ["AUTHORITY_UNREACHABLE", "ROSTER_ROLLBACK", "MEMBER_CONFLICT"])
def test_unanswered_roster_is_not_called_a_foreign_device(app, code) -> None:
    app.answers["two"] = code
    assert reason(app, "unknown") is MoveRefusal.AUTHORITY_UNREACHABLE
    assert device_move.compose_device_moves(app).check(DESKTOP).device_id == DESKTOP


def test_roster_without_this_device_is_not_an_answer(app) -> None:
    app.answers["one"] = roster("one", rows=(row(DESKTOP),))
    assert reason(app, DESKTOP) is MoveRefusal.AUTHORITY_UNREACHABLE


def test_unreadable_directory_is_unreachable(app) -> None:
    def fail():
        raise RuntimeError("closed")

    app._require_orgfs_runtime = fail
    assert reason(app, DESKTOP) is MoveRefusal.AUTHORITY_UNREACHABLE


def test_only_the_named_space_is_asked(app) -> None:
    app.answers["two"] = "AUTHORITY_UNREACHABLE"
    assert [view["spaceId"] for view in device_move.confirmed_rosters(app, "one").views] == ["one"]
    assert device_move.confirmed_rosters(app, "one").complete
    unknown = device_move.confirmed_rosters(app, "missing")
    assert unknown.in_organisation and unknown.complete and unknown.views == ()
