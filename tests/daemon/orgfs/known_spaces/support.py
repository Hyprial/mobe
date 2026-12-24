"""Disk and ledger fixtures shared by the known-space scenarios."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import shutil
import sqlite3

from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from tests.daemon.orgfs.runtime_state.support import reclaim_until


OWNER = "user:batch"
PAYLOAD = b"shared content with no blob reference row"
_TRANSIENT = {
    "batch-incomplete", "blob-durability-busy", "blob-lane-busy", "blob-list-busy",
    "facade-busy", "space-busy", "space-set-changed", "projection-changed",
}


def ledger_file(home: Path) -> Path:
    return home / "orgfs" / "blob-refs.sqlite3"


def seed_inventory(home: Path, *ids: str, replace: bool = False) -> None:
    with closing(sqlite3.connect(ledger_file(home))) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS known_spaces (spaceId TEXT PRIMARY KEY)")
        if replace:
            db.execute("DELETE FROM known_spaces")
        db.executemany("INSERT OR IGNORE INTO known_spaces VALUES (?)", ((sid,) for sid in ids))


def inventory(home: Path) -> set[str]:
    with closing(sqlite3.connect(ledger_file(home))) as db:
        return {row[0] for row in db.execute("SELECT spaceId FROM known_spaces")}


@contextmanager
def writer(home: Path, busy: bool = True):
    """Block other writers only: in WAL mode the list stays readable. See ``unreadable_list``.

    A write of the runtime that is still running is waited for, for at most the five seconds of SQLite's default.
    """
    if not busy:
        yield
        return
    with closing(sqlite3.connect(ledger_file(home))) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            db.rollback()


@contextmanager
def unreadable_list(home: Path):
    """Let every read and write of the list fail, then put the rows back.

    Each change is one transaction, so a write of the runtime never finds the table missing and makes it anew.
    """
    with closing(sqlite3.connect(ledger_file(home))) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("ALTER TABLE known_spaces RENAME TO known_spaces_kept")
        db.execute("CREATE TABLE known_spaces (unexpected TEXT PRIMARY KEY)")
    try:
        yield
    finally:
        with closing(sqlite3.connect(ledger_file(home))) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DROP TABLE known_spaces")
            db.execute("ALTER TABLE known_spaces_kept RENAME TO known_spaces")


@dataclass(frozen=True)
class Catalog:
    home: Path
    space_id: str
    sibling: str
    digest: str
    content: Path

    @property
    def directory(self) -> Path:
        return self.home / "orgfs" / "spaces" / self.space_id

    def queue(self, node: OrgFsRuntime) -> None:
        assert node.blobs.references(digest=self.digest) == ()
        node.blobs.queue_reclaims(None, (self.digest,))

    def assert_sibling_available(self, node: OrgFsRuntime) -> None:
        assert node.facade.read_text(self.sibling, "healthy.md")[0] == "unaffected"


def catalog(home: Path, node: OrgFsRuntime) -> Catalog:
    space_id = node.facade.create_space("catalog").space_id
    sibling = node.facade.create_space("sibling").space_id
    node.facade.write_text(sibling, "healthy.md", "unaffected")
    digest = node.facade.write_bytes(space_id, "shared.bin", PAYLOAD).blob_hash
    assert digest is not None
    node.blobs.release(space_id, digest)
    assert node.facade.read_bytes(space_id, "shared.bin") == PAYLOAD
    return Catalog(home, space_id, sibling, digest, node.blobs._path(digest))


def damage(directory: Path, shape: str) -> None:
    if shape == "empty" or shape == "missing":
        shutil.rmtree(directory)
        if shape == "empty":
            directory.mkdir()
    elif shape in {"marked", "marked-no-writes"}:
        if shape == "marked-no-writes":
            shutil.rmtree(directory)
            directory.mkdir()
        (directory / "join.pending").write_text("{}", encoding="utf-8")
    elif shape == "unreadable":
        (directory / "space.json").unlink()
    else:
        assert shape == "intact"


def observe_reclaim(
    node: OrgFsRuntime, content: Path, *, maintenance: bool = False, busy: bool = False,
) -> list[str]:
    reasons: list[str] = []
    attempt = (lambda: node._maintain_spaces(0)) if maintenance else node._retry_blob_reclaims
    transient = _TRANSIENT if busy else _TRANSIENT | {"space-inventory-incomplete", "space-registration-pending"}
    reclaim_until(
        node,
        lambda: not content.exists() or node.blobs.pending_reclaim_count() == 0
        or bool(set(reasons) - transient),
        attempt=attempt,
        reasons=reasons,
    )
    return reasons
