"""Seed a committed session through receive, then migrate between two serving daemons."""

import json
import sqlite3
from uuid import uuid4

from mobe.core.edge.adapters.transport.transport import ZenohConfig, ZenohTransport
from mobe.core.engine.teleport.protocol import (
    CommitRequest,
    PrepareRequest,
    ReceiveRequest,
)
from mobe.core.engine.teleport.source.link import TeleportLink
from mobe.core.engine.teleport.stream import pack_bundle
from mobe.core.engine.teleport.stream.sessions import TRANSCRIPT
from mobe.core.engine.transfer.archive.bundle import export_bundle
from mobe.kernel import user_service_manager, write_private_file_atomic

from .conftest import (
    SOURCE_NODE,
    TARGET_NODE,
    agent_home,
    agent_rows,
    desired_harness,
    request,
    running,
    teleport,
)


def seed_committed_session(pair, root, name, session, content):
    home = root / "seed"
    write_private_file_atomic(home / "workspace" / "notes", b"carried")
    owner = pair.source.env["MOBE_OWNER"]
    manifest = export_bundle(
        home,
        root / "bundle",
        owner=owner,
        actor=name,
        source_machine="fixture",
        created_at="2026-12-06",
        session_refs=[session],
        identity={
            "selection": {"model": "group/work", "harness": "claude", "transcript": {}}
        },
        extra_files={TRANSCRIPT: (content, 0o600)},
    )
    packed = pack_bundle(root / "bundle", root / "bundle.tar")
    transport = ZenohTransport(
        ZenohConfig(connect=(pair.source.env["MOBE_ZENOH_LISTEN"],))
    )
    try:
        link = TeleportLink(transport)
        operation = uuid4().hex
        link.prepare(
            SOURCE_NODE,
            PrepareRequest(
                operation,
                "fixture",
                SOURCE_NODE,
                owner,
                name,
                f"agent:{owner}:fixture:{name}",
                "claude",
                (),
            ),
        )
        link.send(SOURCE_NODE, operation, packed.path)
        reply = link.receive(
            SOURCE_NODE,
            ReceiveRequest(
                operation,
                manifest.as_dict()["manifest_digest"],
                packed.sha256,
                "claude",
                session,
                (),
            ),
        )
        assert reply.session_ref == session
        link.commit(SOURCE_NODE, CommitRequest(operation))
    finally:
        transport.close()


def binding(daemon, name):
    db = daemon.root / "state" / "lifecycle-operations.sqlite3"
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as connection:
        row = connection.execute(
            "SELECT agent_id, binding_ref, configuration_json FROM model_bindings WHERE member_id=?",
            (agent_rows(daemon)[name],),
        ).fetchone()
    assert json.loads(row[2])["model"] == "group/work"
    return row[:2]


def test_logical_session_moves_before_offline_start(pair, tmp_path):
    name, session = "tp-bound", str(uuid4())
    content = (json.dumps({"type": "user", "sessionId": session}) + "\n").encode()
    seed_committed_session(pair, tmp_path, name, session, content)
    source_id, source_ref = binding(pair.source, name)
    moved = teleport(pair.source, name, TARGET_NODE)
    assert "error" not in moved, moved
    target_id, target_ref = binding(pair.target, name)
    assert target_id != source_id
    assert target_ref != source_ref
    row = desired_harness(pair.target, name)
    assert (row["status"], row["session_ref"]) == ("stopped", session)
    (restored,) = (
        agent_home(pair.target, name).joinpath("model-launch").rglob(f"{session}.jsonl")
    )
    assert restored.read_bytes() == content
    assert not running(pair.target, name)
    assert name not in agent_rows(pair.source)
    assert not agent_home(pair.source, name).exists()
    assert pair.stub_calls() == []
    failed = request(
        pair.target,
        "agent.start",
        {"name": name, "harness": "claude"},
    )
    assert failed["error"]["code"] == "SERVICE_UNAVAILABLE", failed
    expected = {"magpie daemon status"} if user_service_manager() is not None else set()
    assert set(pair.stub_calls()) == expected
    assert not running(pair.target, name)
    assert desired_harness(pair.target, name)["status"] == "stopped"


def test_target_write_failure_keeps_source_incarnation(pair, tmp_path):
    name, session = "tp-rejected", str(uuid4())
    seed_committed_session(pair, tmp_path, name, session, b'{"type":"user"}\n')
    before = binding(pair.source, name)
    db = pair.target.root / "state" / "lifecycle-operations.sqlite3"
    with sqlite3.connect(db) as connection:
        connection.execute(
            "CREATE TRIGGER reject_landing BEFORE INSERT ON harnesses "
            "WHEN NEW.name='tp-rejected' BEGIN SELECT RAISE(ABORT,'private-path-fixture'); END"
        )
    try:
        failed = teleport(pair.source, name, TARGET_NODE)
        assert failed["error"]["code"] == "TELEPORT_LANDING_FAILED", failed
        assert "private-path-fixture" not in json.dumps(failed)
        assert binding(pair.source, name) == before
        assert agent_home(pair.source, name).is_dir()
        assert name not in agent_rows(pair.target)
        assert desired_harness(pair.target, name) is None
    finally:
        with sqlite3.connect(db) as connection:
            connection.execute("DROP TRIGGER reject_landing")
