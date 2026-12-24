"""Exercise the old full-runtime reopen path from #2346 without running commands."""

from uuid import uuid4

import pytest

from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.known_spaces.support import (
    PAYLOAD,
    catalog,
    damage,
    inventory,
    observe_reclaim,
    seed_inventory,
    writer,
)
from tests.daemon.orgfs.runtime_state.support import reclaim_until


@pytest.mark.parametrize("shape", ["empty", "marked"])
def test_second_runtime_does_not_discard_a_listed_directory(tmp_path, runtime, shape):
    """An older offline command opened a second full runtime on the active home."""
    home = tmp_path / "home"
    first = runtime(home, "first")
    case = catalog(home, first)
    seed_inventory(home, case.space_id)
    case.queue(first)
    damage(case.directory, shape)
    second = runtime(home, "second")
    case.assert_sibling_available(second)
    assert case.directory.is_dir()
    assert case.content.is_file()
    assert case.space_id in inventory(home)


def test_second_runtime_completes_an_explicit_pending_purge(tmp_path, runtime):
    """An older full-runtime caller could resume a real purge intent."""
    home = tmp_path / "home"
    first = runtime(home, "first")
    case = catalog(home, first)
    purge = first.facade.create_space("purge-target").space_id
    assert first.facade.write_bytes(purge, "same.bin", PAYLOAD).blob_hash == case.digest
    seed_inventory(home, purge, case.space_id)
    first._write_space_purge_intent(purge, "prepared")
    intent = first._intent_path(purge)
    assert intent.is_file()

    second = runtime(home, "second")
    assert not intent.exists()
    assert not case.directory.with_name(purge).exists()
    assert second.facade.read_bytes(case.space_id, "shared.bin") == PAYLOAD
    assert second.blobs.references(space_id=purge) == ()
    assert purge not in inventory(home)
    assert case.space_id in inventory(home)


def test_externally_lost_open_directory_stops_reclaim_through_restart(tmp_path, runtime):
    home = tmp_path / "home"
    first = runtime(home, "first")
    case = catalog(home, first)
    seed_inventory(home, case.space_id)
    case.queue(first)
    away = home / "saved-catalog"
    case.directory.rename(away)
    assert case.space_id in {space.space_id for space in first.facade.spaces()}
    observe_reclaim(first, case.content)
    assert case.content.is_file()
    first.close()

    second = runtime(home, "second")
    observe_reclaim(second, case.content, maintenance=True)
    assert case.content.is_file()
    assert case.space_id in inventory(home)
    case.assert_sibling_available(second)
    second.close()
    away.rename(case.directory)
    restored = runtime(home, "restored")
    assert restored.facade.read_bytes(case.space_id, "shared.bin") == PAYLOAD


def test_second_runtime_keeps_other_content_when_unlisted_empty_directory_is_removed(tmp_path, runtime):
    """An older full-runtime caller could encounter a fresh space before space.json existed."""
    home = tmp_path / "home"
    first = runtime(home, "first")
    case = catalog(home, first)
    seed_inventory(home, case.space_id)
    fresh = case.directory.with_name(str(uuid4()))
    fresh.mkdir()
    case.queue(first)
    second = runtime(home, "second")
    case.assert_sibling_available(second)
    assert second.facade.read_bytes(case.space_id, "shared.bin") == PAYLOAD
    assert not fresh.exists()
    assert fresh.name not in inventory(home)


@pytest.mark.parametrize("listed", [False, True], ids=["unlisted", "listed"])
def test_refusal_only_survives_restart_when_the_missing_space_was_listed(tmp_path, runtime, listed):
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    case.queue(first)
    first.close()
    seed_inventory(home, *([case.space_id] if listed else []), replace=True)
    damage(case.directory, "unreadable")
    with writer(home):
        refusing = runtime(home, "refusing")
        assert refusing.facade.has_refused_space(case.space_id)
        case.directory.rename(home / "away")
        reasons = []
        reclaim_until(refusing, lambda: "space-refused" in reasons, reasons=reasons)
        assert case.content.is_file()
        assert (case.space_id in inventory(home)) is listed
        refusing.close()
    restarted = runtime(home, "restarted")
    if not listed:
        assert not restarted.facade.has_refused_space(case.space_id)
    observe_reclaim(restarted, case.content, maintenance=True)
    assert case.content.exists() is listed
    case.assert_sibling_available(restarted)


def test_registration_survives_directory_lost_before_ledger_write(tmp_path, runtime):
    home = tmp_path / "home"
    initial = runtime(home)
    case = catalog(home, initial)
    initial.close()
    seed_inventory(home, replace=True)
    with writer(home):
        first = runtime(home, "first")
        assert first.facade.read_bytes(case.space_id, "shared.bin") == PAYLOAD
        assert case.space_id not in inventory(home)
        damage(case.directory, "missing")
    reclaim_until(first, lambda: case.space_id in inventory(home), attempt=lambda: first._maintain_spaces(0))
    case.queue(first)
    first.close()
    second = runtime(home, "second")
    observe_reclaim(second, case.content)
    assert case.content.is_file()
    case.assert_sibling_available(second)


def _end_write(node):
    """Wait for the list write in flight, if there is one; it cannot end in a later step then."""
    with node.facade._lock:
        write = node._known_spaces._write
    assert write is None or write[1].done.wait(5)


def _open_with_failed_registration(home, runtime):
    """Open the active runtime while every write of the list fails; its spaces stay waiting for the list."""
    initial = runtime(home)
    case = catalog(home, initial)
    departing = initial.facade.create_space("purge-target").space_id
    assert initial.facade.write_bytes(departing, "same.bin", PAYLOAD).blob_hash == case.digest
    initial.close()
    seed_inventory(home, case.space_id, replace=True)
    with writer(home):
        first = runtime(home, "first")
        _end_write(first)
        assert departing not in inventory(home)
    assert departing in first._known_spaces.pending
    return case, departing, first


def _purge_from_second_runtime(home, runtime, departing):
    second = runtime(home, "second")
    assert second.purge_space(departing)["purged"]
    assert departing not in inventory(home)
    assert second.blobs.references(space_id=departing) == ()
    return second


def test_foreign_purge_then_late_registration_can_be_cleared(tmp_path, runtime):
    """An older full-runtime caller can overlap the active runtime's delayed registration."""
    home = tmp_path / "home"
    case, departing, first = _open_with_failed_registration(home, runtime)
    second = _purge_from_second_runtime(home, runtime, departing)
    reclaim_until(first, lambda: departing in inventory(home), attempt=lambda: first._maintain_spaces(0))
    first.close()
    assert second.purge_space(departing)["purged"]
    assert departing not in inventory(home)
    assert second.facade.read_bytes(case.space_id, "shared.bin") == PAYLOAD


def test_registration_that_ended_before_a_foreign_purge_is_not_repeated(tmp_path, runtime):
    """The active runtime may read the result of its write only after the other runtime removed the row."""
    home = tmp_path / "home"
    case, departing, first = _open_with_failed_registration(home, runtime)
    first._register_spaces()
    _end_write(first)
    assert departing in inventory(home)
    assert departing in first._known_spaces.pending
    second = _purge_from_second_runtime(home, runtime, departing)
    first._maintain_spaces(0)
    _end_write(first)
    assert departing not in first._known_spaces.pending
    assert departing not in inventory(home)
    first.close()
    second.close()
    restarted = runtime(home, "restarted")
    assert departing not in {space.space_id for space in restarted.facade.spaces()}
    assert not restarted.facade.has_refused_space(departing)
    assert not case.directory.with_name(departing).exists()
    assert restarted.facade.read_bytes(case.space_id, "shared.bin") == PAYLOAD
