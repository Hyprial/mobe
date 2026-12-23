"""Seed a committed session through receive, then migrate between two serving daemons.

Decision record (S6 slice A4, 2026-12-22):
- Overrides the module-scoped ``pair`` fixture locally to run the two serving
  daemons and the seeding ``TeleportLink`` session on python, rust, and both
  mixed python/rust source-vs-target directions via ``MOBE_TRANSPORT_IMPL``
  (for the isolated daemon subprocesses) and ``open_transport_session`` (for
  the in-process seeding client).
"""

from collections.abc import Iterator
from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import socket
import sqlite3
import tempfile
from uuid import uuid4

import pytest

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
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    open_transport_session,
    require_transport_impl,
)

from .conftest import (
    Pair,
    SOURCE_NODE,
    TARGET_NODE,
    _daemon,
    _stop,
    _stub_directory,
    agent_home,
    agent_rows,
    desired_harness,
    free_tcp_endpoint,
    request,
    running,
    short_temp_root,
    teleport,
)


@dataclass
class _TypedPair(Pair):
    source_impl: str = "python"
    target_impl: str = "python"


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@pytest.fixture(
    scope="module",
    params=[
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def pair(
    _warm_native_transport: None, request: pytest.FixtureRequest
) -> Iterator[_TypedPair]:
    source_impl, target_impl = request.param
    require_transport_impl(source_impl)
    require_transport_impl(target_impl)
    root = Path(tempfile.mkdtemp(prefix="tp-", dir=short_temp_root()))
    calls_log = root / "stub-calls.log"
    stubs = _stub_directory(root, calls_log)
    endpoint = free_tcp_endpoint()
    source = _daemon(root, "src", SOURCE_NODE, stubs, listen=endpoint)
    target = _daemon(root, "tgt", TARGET_NODE, stubs, connect=endpoint)
    source.env["MOBE_TRANSPORT_IMPL"] = source_impl
    target.env["MOBE_TRANSPORT_IMPL"] = target_impl
    try:
        with socket.socket() as offline:
            offline.bind(("127.0.0.1", 0))
            addr = f"127.0.0.1:{offline.getsockname()[1]}"
            for daemon in (source, target):
                daemon.env["MAGPIE_ADDR"] = addr
            source.start()
            target.start()
            yield _TypedPair(
                root,
                source,
                target,
                calls_log,
                source_impl=source_impl,
                target_impl=target_impl,
            )
    finally:
        _stop(source)
        _stop(target)
        shutil.rmtree(root, ignore_errors=True)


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
    transport = open_transport_session(
        pair.source_impl,
        connect=(pair.source.env["MOBE_ZENOH_LISTEN"],),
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
