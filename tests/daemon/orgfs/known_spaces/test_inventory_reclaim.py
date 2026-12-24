"""Named cells for disk inventory, startup, and maintenance reclamation."""

from contextlib import closing
import json
import sqlite3

import pytest

from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.known_spaces.support import (
    PAYLOAD,
    catalog,
    damage,
    inventory,
    ledger_file,
    observe_reclaim,
    seed_inventory,
    writer,
)
from tests.daemon.orgfs.runtime_state.support import reclaim_until


@pytest.mark.parametrize("listed", [False, True], ids=["unlisted", "listed"])
@pytest.mark.parametrize("shape", ["intact", "empty", "marked", "marked-no-writes", "unreadable", "missing"])
@pytest.mark.parametrize("phase", ["startup", "maintenance"])
@pytest.mark.parametrize("busy", [False, True], ids=["idle-ledger", "busy-ledger"])
def test_inventory_and_reclaim_matrix(tmp_path, runtime, listed, shape, phase, busy):
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    if phase == "startup":
        case.queue(first)
    first.close()
    seed_inventory(home, *([case.space_id] if listed else []), replace=True)
    damage(case.directory, shape)

    with writer(home, busy and phase == "startup"):
        node = runtime(home)
        case.assert_sibling_available(node)
        if busy and phase == "startup":
            assert case.content.is_file(), "startup with a busy ledger must preserve the candidate"
    if phase == "maintenance":
        case.queue(node)
        with writer(home, busy):
            if busy:
                observe_reclaim(node, case.content, maintenance=True, busy=True)
                assert case.content.is_file(), "maintenance with a busy ledger must preserve the candidate"
    observe_reclaim(node, case.content, maintenance=True)
    case.assert_sibling_available(node)

    if shape == "intact":
        assert node.facade.read_bytes(case.space_id, "shared.bin") == PAYLOAD
    else:
        assert case.directory.exists() == (shape in {"marked", "unreadable"} or (listed and shape != "missing"))
    registered = listed or shape in {"intact", "marked", "unreadable"}
    assert case.content.exists() == registered
    reclaim_until(
        node, lambda: (case.space_id in inventory(home)) == registered, attempt=lambda: node._maintain_spaces(0),
    )


@pytest.mark.parametrize("checkout", [False, True], ids=["plain", "checkout-enabled"])
def test_catalog_missing_only_space_json_is_registered(tmp_path, runtime, checkout):
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    case.queue(first)
    if checkout:
        assert first.checkout(case.space_id, True)["enabled"] is True
    first.close()
    seed_inventory(home, replace=True)
    (case.directory / "space.json").unlink()
    node = runtime(home)
    case.assert_sibling_available(node)
    assert case.directory.is_dir() and case.content.is_file()
    reclaim_until(node, lambda: case.space_id in inventory(home), attempt=lambda: node._maintain_spaces(0))


def test_checkout_record_registers_a_missing_directory_before_config_changes(tmp_path, runtime):
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    case.queue(first)
    first.close()
    seed_inventory(home, replace=True)
    damage(case.directory, "missing")
    config = home / "orgfs" / "checkouts.json"
    config.write_text(json.dumps({"schemaVersion": 1, "spaces": [case.space_id]}), encoding="utf-8")
    node = runtime(home)
    case.assert_sibling_available(node)
    assert case.content.exists()
    reclaim_until(node, lambda: case.space_id in inventory(home), attempt=lambda: node._maintain_spaces(0))


def test_initial_inventory_creation_defers_while_ledger_is_locked(tmp_path, runtime):
    home = tmp_path / "home"
    first = runtime(home)
    space = first.facade.create_space("healthy").space_id
    digest = first.blobs.put(space, b"unreferenced digest", reason="test")
    path = first.blobs._path(digest)
    first.blobs.queue_reclaims(space, (digest,))
    first.close()
    with closing(sqlite3.connect(ledger_file(home))) as db, db:
        db.execute("DROP TABLE IF EXISTS known_spaces")

    with writer(home):
        node = runtime(home)
        assert node.facade.spaces()[0].space_id == space
        assert path.is_file(), "the first busy inventory must not delete bytes"
        assert node.blobs.pending_reclaim_count() == 1
    reclaim_until(node, lambda: not path.exists(), attempt=lambda: node._maintain_spaces(0))
    assert inventory(home) == {space}


def test_unreadable_inventory_does_not_retire_an_unfinished_join(tmp_path, runtime):
    home = tmp_path / "home"
    first = runtime(home)
    case = catalog(home, first)
    case.queue(first)
    first.close()
    damage(case.directory, "marked")
    with closing(sqlite3.connect(ledger_file(home))) as db, db:
        db.execute("DROP TABLE IF EXISTS known_spaces")
        db.execute("CREATE TABLE known_spaces (unexpected TEXT PRIMARY KEY)")

    node = runtime(home)
    assert case.space_id not in node._known_spaces.pending
    case.assert_sibling_available(node)
    assert (case.directory / "join.pending").is_file()
    assert case.content.exists()
    with closing(sqlite3.connect(ledger_file(home))) as db, db:
        assert db.execute("SELECT COUNT(*) FROM known_spaces").fetchone() == (0,)
