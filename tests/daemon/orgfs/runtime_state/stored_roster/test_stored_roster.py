# Decisions (#2823, coordinator ruling t1rd, 2026-12-25):
# - After a restart the removals of the roster stored on this disk hold until the
#   sidecar answers.  The file only refuses devices; it never admits one.
# - The files here have the shape the sidecar writes: ``members`` is a map by
#   device, while a status answer lists the rows.
"""The removals of the stored roster, before the sidecar answers and while it does not."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application.messaging.orgfs_binding import TailnetDeviceOwners, space_tailnet
from mobe.core.edge.adapters.storage.replicated_spaces.sync import SyncError
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.edge.services.tailnet import stored_removals

from ..removal.test_roster_device_check import A1, B1, B2, Rig, _row
from ..support import Peers, eventually

SOURCES = Path(__file__).resolve().parents[5] / "src"


def _rows(states: dict[str, str]) -> list[dict[str, str]]:
    return [_row(device, state) for device, state in states.items()]


def _store(home: Path, **tailnets: tuple[int, dict[str, str]]) -> Path:
    path = home / "tailnet" / "membership.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schemaVersion": 1, "operations": {}, "tailnets": {
        tailnet: {"tailnetId": tailnet, "revision": revision, "members": {
            row["deviceId"]: row for row in _rows(states)
        }} for tailnet, (revision, states) in tailnets.items()
    }}))
    return path


class Sidecar:
    """A sidecar that is down until ``answer`` gives it a roster."""

    def __init__(self, home: Path) -> None:
        self.now, self.reads, self.events = 0.0, 0, []
        self.rows: list[dict[str, Any]] | None = None
        self.hint = TailnetDeviceOwners(
            self.status, clock=lambda: self.now, tailnet_of=lambda space: space,
            stored=lambda: stored_removals(home), log=lambda _level, event, **_fields: self.events.append(event),
        )

    def status(self) -> dict[str, Any]:
        self.reads += 1
        if self.rows is None:
            raise TimeoutError("roster read timed out")
        return {"tailnets": self.rows}

    def answer(self, **tailnets: tuple[int, dict[str, str]]) -> None:
        self.rows = [
            {"tailnetId": tailnet, "memberReady": True, "revision": revision, "members": _rows(states)}
            for tailnet, (revision, states) in tailnets.items()
        ]

    def removed(self, space: str = "org") -> frozenset[str]:
        return self.hint.removed_devices(space)

    def later(self) -> None:
        self.now += 10.0


GONE, BACK = {A1: "active", B2: "tombstone"}, {A1: "active", B2: "active"}


@pytest.fixture
def sidecar(tmp_path: Path) -> Sidecar:
    return Sidecar(tmp_path)


def test_a_restart_keeps_a_removal_before_the_roster_is_read(peers: Peers, tmp_path: Path) -> None:
    rig = Rig(peers)
    _store(tmp_path / "b1", **{rig.space: (2, {A1: "active", B1: "active", B2: "tombstone"})})
    rig.rosters[B1] = None
    rig.b1.reopen()

    def status() -> dict[str, Any]:
        raise TimeoutError("roster read timed out")

    rig.b1.runtime.bind_device_owner_hint(TailnetDeviceOwners(
        status, ttl=0.0, tailnet_of=lambda space: space_tailnet(rig.b1.fs, space),
        stored=lambda: stored_removals(tmp_path / "b1"),
    ))
    rig.write(rig.b1, "after")

    for space in (rig.space, rig.acl):
        with pytest.raises(SyncError) as refused:
            rig.b2.sync(space).sync_from(B1)
        assert refused.value.code == "not-a-member"
    rig.a1.sync(rig.space).sync_from(B1)

    def arrived() -> None:
        assert rig.text(rig.a1, rig.b1, "after") == "after"

    eventually(arrived)


def test_the_answer_replaces_the_stored_roster(sidecar: Sidecar, tmp_path: Path) -> None:
    _store(tmp_path, org=(2, GONE))
    assert sidecar.removed() == {B2}

    sidecar.answer(org=(3, BACK))
    sidecar.later()

    assert sidecar.removed() == frozenset()


def test_a_failed_read_is_repeated_after_the_pause_and_then_refuses(sidecar: Sidecar) -> None:
    sidecar.answer(org=(2, {**BACK, B1: "tombstone"}))
    assert sidecar.removed() == {B1}
    sidecar.rows = None
    sidecar.now, sidecar.reads = 10.0, 0
    assert sidecar.removed() == {B1}

    sidecar.answer(org=(3, {**GONE, B1: "tombstone"}))
    assert (sidecar.removed(), sidecar.reads) == ({B1}, 1)
    sidecar.now += 1.0

    assert (sidecar.removed(), sidecar.reads) == ({B1, B2}, 2)


def test_a_first_read_that_fails_does_not_count_as_no_removal(sidecar: Sidecar) -> None:
    assert (sidecar.removed(), sidecar.reads) == (frozenset(), 1)
    sidecar.answer(org=(2, GONE))
    sidecar.now += 1.0
    assert (sidecar.removed(), sidecar.reads) == ({B2}, 2)


def test_the_stored_roster_is_read_again_while_the_sidecar_does_not_answer(sidecar: Sidecar, tmp_path: Path) -> None:
    _store(tmp_path, org=(1, BACK))
    assert sidecar.removed() == frozenset()

    _store(tmp_path, org=(2, GONE))
    sidecar.later()

    assert sidecar.removed() == {B2}


def test_an_older_file_does_not_replace_a_newer_answer(sidecar: Sidecar, tmp_path: Path) -> None:
    sidecar.answer(org=(5, GONE), other=(1, BACK))
    assert sidecar.removed() == {B2}
    sidecar.rows = None
    _store(tmp_path, org=(4, BACK), other=(2, GONE))

    for _ in range(2):
        sidecar.later()
        assert (sidecar.removed(), sidecar.removed("other")) == ({B2}, {B2})


def test_an_answer_stands_against_a_file_of_the_same_revision(sidecar: Sidecar, tmp_path: Path) -> None:
    _store(tmp_path, org=(3, {**BACK, B1: "tombstone"}))
    assert sidecar.removed() == {B1}

    sidecar.answer(org=(3, GONE))
    sidecar.later()
    assert sidecar.removed() == {B2}
    sidecar.rows = None
    sidecar.later()

    assert sidecar.removed() == {B2}


def test_an_answer_that_arrives_while_the_file_is_read_stands(tmp_path: Path) -> None:
    newer = [{"tailnetId": "org", "memberReady": True, "revision": 1, "members": _rows(GONE)}]

    def stored() -> dict[str, tuple[int, frozenset[str]]]:
        hint._removals._refresh()
        return {"org": (9, frozenset())}

    hint = TailnetDeviceOwners(lambda: {"tailnets": newer}, clock=lambda: 0.0, tailnet_of=lambda _s: "org", stored=stored)
    assert hint.removed_devices("org") == {B2}


def test_each_organization_keeps_its_own_removals(sidecar: Sidecar, tmp_path: Path) -> None:
    _store(tmp_path, org=(7, GONE), other=(1, {A1: "tombstone", B2: "active"}))

    assert (sidecar.removed("org"), sidecar.removed("other")) == ({B2}, {A1})
    assert sidecar.removed("third") == frozenset()


def test_an_organization_that_was_left_is_dropped(sidecar: Sidecar, tmp_path: Path) -> None:
    sidecar.answer(org=(7, GONE), other=(2, GONE))
    assert sidecar.removed() == {B2}
    sidecar.rows = None

    _store(tmp_path, other=(2, GONE))
    sidecar.later()
    assert (sidecar.removed("org"), sidecar.removed("other")) == (frozenset(), {B2})

    _store(tmp_path, org=(1, {A1: "tombstone"}), other=(2, GONE))
    sidecar.later()
    assert sidecar.removed("org") == {A1}


def test_joining_again_with_a_lower_revision_is_taken_from_the_next_answer(sidecar: Sidecar, tmp_path: Path) -> None:
    """Leaving and joining again between two reads: the file waits for one answer, the answer does not wait."""

    sidecar.answer(org=(9, GONE))
    assert sidecar.removed() == {B2}
    _store(tmp_path, org=(1, BACK))
    sidecar.answer(org=(1, BACK))
    sidecar.later()
    assert sidecar.removed() == frozenset()

    sidecar.rows = None
    _store(tmp_path, org=(2, GONE))
    sidecar.later()
    assert sidecar.removed() == {B2}


@pytest.mark.parametrize("damage", ["absent", "not-json", "no-members", "unknown-schema"])
def test_a_file_that_cannot_be_used_changes_nothing(sidecar: Sidecar, tmp_path: Path, damage: str) -> None:
    path = _store(tmp_path, org=(2, GONE))
    assert sidecar.removed() == {B2}
    if damage == "absent":
        path.unlink()
    else:
        path.write_text({
            "not-json": "{", "no-members": '{"schemaVersion": 1, "tailnets": {"org": {"revision": 3}}}',
            "unknown-schema": '{"schemaVersion": 2, "tailnets": {}}',
        }[damage])
        with pytest.raises(ForwardingSidecarError) as unreadable:
            stored_removals(tmp_path)
        assert unreadable.value.code == "MEMBERSHIP_STORE_INVALID"
    sidecar.later()

    assert sidecar.removed() == {B2}
    assert ("orgfs.gate.stored-roster-unreadable" in sidecar.events) is (damage != "absent")


def test_the_stored_roster_never_admits_a_device(sidecar: Sidecar, tmp_path: Path) -> None:
    _store(tmp_path, org=(2, GONE))

    assert sidecar.removed() == {B2}
    assert sidecar.hint.lookup_with_status(A1) == (None, True)
    assert stored_removals(tmp_path) == {"org": (2, frozenset({B2}))}


def test_only_the_removal_check_uses_the_stored_roster() -> None:
    users = {
        path.relative_to(SOURCES / "mobe/core").as_posix()
        for path in SOURCES.rglob("*.py") if "stored_removals" in path.read_text(encoding="utf-8")
    }
    assert users == {
        "app/application/messaging/orgfs_bridge.py", "edge/services/tailnet/__init__.py",
        "edge/services/tailnet/maintenance/__init__.py", "edge/services/tailnet/maintenance/store.py",
    }
