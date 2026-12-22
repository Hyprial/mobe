"""Cold inputs for the delivered UC01 case. Export only from the pinned pre-cutover checkout."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from mobe.core.domain.messaging.conversations.record.contracts import RecordEntry, RecordRef
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from tests.support.golden.app import NODE, OWNER_USER

SOURCE = "1e91582f9b3c20c103618b2604c24b144ee24fbd"
FILES = Path(__file__).resolve().parents[3] / "fixtures" / "user_cell" / "uc01" / "delivered-install"
DATABASES = ("inbox", "conversation-records")


def install_databases(home: Path) -> None:
    state = home / "state"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in DATABASES:
        path = state / f"{name}.sqlite3"
        path.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(path)) as db:
            db.executescript((FILES / f"{name}.sql").read_text(encoding="utf-8"))
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def archive() -> dict:
    data = json.loads((FILES / "archive.json").read_text(encoding="utf-8"))
    assert data["sourceCommit"] == SOURCE
    return data


def install_segments(home: Path) -> None:
    data = archive()
    store = OrgFsRuntime(home / "baseline-history", node_id=NODE, author=OWNER_USER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    try:
        fs = store.facade
        space = fs.create_space("mobe-home", space_id=data["space"]).space_id
        parents = {part for path in data["segments"] for part in Path(path).parents if part != Path(".")}
        for part in sorted(parents, key=lambda p: (len(p.parts), p.parts)):
            fs.mkdir(space, part.as_posix())
        for path, text in data["segments"].items():
            fs.write_text(space, path, text, create_only=True)
    finally:
        store.close()


def check_archived_bodies(home: Path, message_id: str) -> list[str]:
    """Read both original locations and compare the bytes to their queue grants."""
    store = OrgFsRuntime(home / "baseline-history", node_id=NODE, author=OWNER_USER, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    try:
        def opened(name):
            uri = (home / "state" / f"{name}.sqlite3").as_uri() + "?mode=ro"
            return closing(sqlite3.connect(uri, uri=True))

        sources = []
        with opened("inbox") as db, opened("conversation-records") as index:
            for table, offset in (("inbox", "arrival_id"), ("sender_copies", "rowid")):
                [(position, sender, recipient, conv, raw, checksum, address)] = db.execute(
                    f"SELECT {offset},sender,recipient,conversation_id,payload,body_payload_sha256,body_ref "
                    f"FROM {table} WHERE message_id=?",
                    (message_id,),
                ).fetchall()
                ref = RecordRef.parse(address)
                assert ref is not None
                content, _ = store.facade.read_text(ref.space_id, ref.path)
                entry = next(item for line in content.splitlines()
                             if (item := RecordEntry.from_line(line)) is not None and item.key == ref.key)
                assert (entry.message_id, entry.source, entry.sender, entry.recipient, entry.conversation_id) == (
                    message_id, table, sender, recipient, conv,
                )
                assert entry.body == raw and entry.payload_sha256 == checksum == hashlib.sha256(raw).hexdigest()
                assert entry.position == position
                assert index.execute(
                    "SELECT status, ref, payload_sha256, cell_id FROM records WHERE source=? AND position=?",
                    (table, position),
                ).fetchall() == [("granted", address, checksum, entry.cell_id)]
                sources.append(entry.source)
        return sources
    finally:
        store.close()


def _export(destination: Path) -> None:
    import os
    import subprocess
    import tempfile
    from unittest.mock import patch as patch_env

    import pytest
    from tests.daemon.acceptance.acceptance_support import session
    from tests.daemon.conversations.user_target.user_target_support import boot_with_user_agent
    from tests.integration.upgrades.user_cell import installed_cases as original
    from tests.support.runtime.environment import isolated_environment
    from tests.support.golden.app import ALPHA, build_golden_daemon, close_golden_daemon, release_determinism

    checkout = Path(original.__file__).resolve().parents[4]
    assert subprocess.check_output(["git", "-C", checkout, "rev-parse", "HEAD"], text=True).strip() == SOURCE
    subprocess.run(["git", "-C", checkout, "diff", "--quiet", "HEAD", "--", "src", "tests"], check=True)
    destination.mkdir(parents=True, exist_ok=False)
    with (
        tempfile.TemporaryDirectory() as temp,
        patch_env.dict(os.environ, isolated_environment(Path(temp)), clear=True),
        pytest.MonkeyPatch.context() as patch,
    ):
        daemon = build_golden_daemon(Path(temp), patch, bypass=False, links=False, user_agent=True)
        try:
            booted = boot_with_user_agent(lambda **_: daemon, patch)
            send = original.send
            answers = []

            def capture(*args, **kwargs):
                result = send(*args, **kwargs)
                answers.append(result)
                return result

            patch.setattr(original, "send", capture)
            original.delivered_installation(booted)
            [answer] = answers
            message_id = answer["messageId"]
            [status] = daemon.app.handle("message.status", {**session(ALPHA), "messageId": message_id})["records"]
            [push] = booted.logs.named("send.user_push")
            [gateway] = json.loads((daemon.app.mobe_home / "channels.json").read_text())["gateways"]
            data = {"sourceCommit": SOURCE, "delivery": answer["deliveries"][0], "status": status,
                    "defaultRoute": gateway["defaultRoute"],
                    "push": {key: push[key] for key in ("messageId", "targets")}, "segments": {}}
            fs = daemon.app._require_orgfs_runtime().facade.inner
            for name in DATABASES:
                with closing(sqlite3.connect(daemon.app.state_dir / f"{name}.sqlite3")) as db:
                    sql = "\n".join(line.rstrip() for line in "\n".join(db.iterdump()).splitlines()) + "\n"
                    (destination / f"{name}.sql").write_text(sql, encoding="utf-8")
                    if name == "conversation-records":
                        for (address,) in db.execute("SELECT ref FROM records ORDER BY source, position"):
                            ref = RecordRef.parse(address)
                            assert ref is not None and data.setdefault("space", ref.space_id) == ref.space_id
                            data["segments"][ref.path] = fs.read_text(ref.space_id, ref.path)[0]
            (destination / "archive.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        finally:
            close_golden_daemon(daemon.app)
            release_determinism()


if __name__ == "__main__":
    import sys

    _export(Path(sys.argv[1]))
