# Decision record (file header; no inline comments by repository rule):
# - Issue #2673: teleporting a headless agent with a logical model binding
#   exports only the recorded session transcript and excludes ``model-launch``
#   from the bundle, then deletes the entire source agent home after landing.
#   Any other conversation under ``<home>/model-launch/`` (whether in a sibling
#   directory from an earlier model selection or in the same directory) is
#   silently deleted from the source without arriving on the target.
# - Both daemons in ``bound_pair`` are real ``IsolatedDaemon`` processes joined
#   over real loopback Zenoh, using the real SQLite desired-state and model-
#   binding stores, real agent home, real bundle export/pack/unpack/landing,
#   and real ``teleport.run`` IPC handler.
# - Only external programs outside mobe are replaced, matching ``conftest.py``:
#   ``PATH`` stubs for ``ssh``, ``rsync``, ``scp``, ``claude`` and ``magpie``;
#   a small stdlib wrapper around ``tests/fixtures/harnesses/fake_claude_sdk.py``
#   via ``MOBE_BUNDLED_SDK_BOOTSTRAP`` so each agent keeps its pinned session
#   UUID across cell-policy reconcile launches; and a loopback HTTP catalog on
#   the source's ``MAGPIE_ADDR`` answering ``/`` and ``/v1/models`` so
#   ``agent.model.configure`` and ``agent.start`` launch a real running worker.
# - Three cases:
#   1. older conversation in a sibling directory of ``<home>/model-launch/``
#      (must be refused with nothing stopped or deleted);
#   2. older conversation in the same ``<home>/model-launch/<digest>/...``
#      directory (must be refused with nothing stopped or deleted);
#   3. guard with only one conversation (must move as today).
"""Teleport must refuse deleting other conversations in model-launch (#2673)."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from mobe.core.engine.transfer.archive.session_files import (
    claude_session_target_in_session_root,
)
from mobe.core.runtime.ports.interface import binding_directory
from mobe.kernel import (
    HarnessLaunchSpec,
    user_service_manager,
    write_private_file_atomic,
)

from ..conftest import (
    CHUNK,
    FAKE_CLAUDE,
    SOURCE_NODE,
    TARGET_NODE,
    WORKER_START_SECONDS,
    IsolatedDaemon,
    Pair,
    _daemon,
    _stop,
    _stub_directory,
    agent_home,
    agent_rows,
    connector,
    desired_harness,
    free_tcp_endpoint,
    ok,
    running,
    short_temp_root,
    staging_entries,
    teleport,
    tree_digest,
    wait_policy_settled,
    wait_running,
)
from ..test_logical_model import seed_committed_session

PAYLOAD = CHUNK + 4096
EARLIER_MODEL = "group/earlier"
CURRENT_MODEL = "group/work"
CATALOG_MODELS = (EARLIER_MODEL, CURRENT_MODEL)


@dataclass(frozen=True)
class BoundPair:
    pair: Pair
    sessions_file: Path


@dataclass(frozen=True)
class SeededBoundAgent:
    name: str
    home: Path
    current_session: str
    current_path: Path
    current_bytes: bytes
    older_session: str | None = None
    older_path: Path | None = None
    older_bytes: bytes | None = None


@contextmanager
def _catalog_server() -> Iterator[str]:
    server_pid = os.getpid()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/":
                payload: dict[str, Any] = {
                    "name": "magpie",
                    "pid": server_pid,
                    "version": "1",
                }
            elif self.path == "/v1/models":
                payload = {"data": [{"id": model} for model in CATALOG_MODELS]}
            else:
                self.send_error(404)
                return
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *_args: object) -> None:
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join(timeout=10.0)


def _write_sdk_bootstrap(root: Path) -> tuple[Path, Path]:
    sessions_file = root / "pinned-sessions.json"
    sessions_file.write_text("{}\n", encoding="utf-8")
    bootstrap = root / "fake_claude_pinned.py"
    program = "\n".join(
        [
            "from __future__ import annotations",
            "import json",
            "import os",
            "import runpy",
            "import sys",
            "from pathlib import Path",
            "",
            "sessions_path = Path(__file__).with_name('pinned-sessions.json')",
            "if '--probe' not in sys.argv and not os.environ.get('FAKE_CLAUDE_SESSION_ID'):",
            "    agent_dir = os.environ.get('MOBE_AGENT_DIR', '')",
            "    if agent_dir and sessions_path.is_file():",
            "        mapping = json.loads(sessions_path.read_text(encoding='utf-8'))",
            "        pinned = mapping.get(agent_dir) or mapping.get(str(Path(agent_dir).resolve()))",
            "        if isinstance(pinned, str) and pinned:",
            "            os.environ['FAKE_CLAUDE_SESSION_ID'] = pinned",
            f"runpy.run_path({str(FAKE_CLAUDE)!r}, run_name='__main__')",
            "",
        ]
    )
    bootstrap.write_text(program, encoding="utf-8")
    return bootstrap, sessions_file


def _pin_session(sessions_file: Path, home: Path, session_ref: str) -> None:
    mapping = json.loads(sessions_file.read_text(encoding="utf-8"))
    mapping[str(home)] = session_ref
    mapping[str(home.resolve())] = session_ref
    temporary = sessions_file.with_suffix(".tmp")
    temporary.write_text(json.dumps(mapping), encoding="utf-8")
    os.replace(temporary, sessions_file)


@pytest.fixture(scope="module")
def bound_pair() -> Iterator[BoundPair]:
    root = Path(tempfile.mkdtemp(prefix="tp-conv-", dir=short_temp_root())).resolve()
    calls_log = root / "stub-calls.log"
    stubs = _stub_directory(root, calls_log)
    bootstrap, sessions_file = _write_sdk_bootstrap(root)
    endpoint = free_tcp_endpoint()
    source = _daemon(root, "src", SOURCE_NODE, stubs, listen=endpoint)
    target = _daemon(root, "tgt", TARGET_NODE, stubs, connect=endpoint)
    target.env["MAGPIE_ADDR"] = free_tcp_endpoint().removeprefix("tcp/")
    source.env["MOBE_BUNDLED_SDK_BOOTSTRAP"] = str(bootstrap)
    target.env["MOBE_BUNDLED_SDK_BOOTSTRAP"] = str(bootstrap)
    with _catalog_server() as catalog_addr:
        source.env["MAGPIE_ADDR"] = catalog_addr
        try:
            source.start()
            target.start()
            yield BoundPair(Pair(root, source, target, calls_log), sessions_file)
        finally:
            _stop(source)
            _stop(target)
            shutil.rmtree(root, ignore_errors=True)


def _pid(daemon: IsolatedDaemon, name: str) -> int | None:
    item = connector(daemon, name)
    return None if item is None else item.get("pid")


def _binding(daemon: IsolatedDaemon, name: str, expected_model: str) -> tuple[str, str]:
    database = daemon.root / "state" / "lifecycle-operations.sqlite3"
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as conn:
        row = conn.execute(
            "SELECT agent_id, binding_ref, configuration_json FROM model_bindings WHERE member_id=?",
            (agent_rows(daemon)[name],),
        ).fetchone()
    assert row is not None, name
    assert json.loads(row[2])["model"] == expected_model, row
    return str(row[0]), str(row[1])


def _wait_cell_revision(
    daemon: IsolatedDaemon, name: str, *, timeout: float = 30.0
) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = ok(daemon, "agent.model.status", {"name": name})
        revision = status.get("cell", {}).get("revision")
        if isinstance(revision, int) and revision >= 1:
            return revision
        time.sleep(0.1)
    raise AssertionError(f"cell revision for {name} never settled")


def _wait_session_ref(
    daemon: IsolatedDaemon,
    name: str,
    expected: str,
    *,
    timeout: float = WORKER_START_SECONDS,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (desired_harness(daemon, name) or {}).get("session_ref") == expected:
            return True
        time.sleep(0.25)
    return False


def _configure_model(
    daemon: IsolatedDaemon,
    name: str,
    *,
    model: str,
    operation_id: str,
    binding_revision: int,
    cell_revision: int,
) -> tuple[dict[str, Any], int]:
    configured = ok(
        daemon,
        "agent.model.configure",
        {
            "name": name,
            "operationId": operation_id,
            "expectedBindingRevision": binding_revision,
            "expectedCellRevision": cell_revision,
            "configuration": {
                "harness": "claude",
                "mode": "headless",
                "model": model,
            },
        },
    )
    binding = configured.get("binding")
    assert isinstance(binding, dict), configured
    next_cell_rev = configured.get("cell", {}).get("revision")
    if not isinstance(next_cell_rev, int):
        next_cell_rev = _wait_cell_revision(daemon, name)
    return binding, next_cell_rev


def _transcript_bytes(session_ref: str, workspace: Path, label: str) -> bytes:
    return (
        json.dumps(
            {
                "type": "user",
                "sessionId": session_ref,
                "cwd": str(workspace),
                "turn": label,
            }
        )
        + "\n"
    ).encode("utf-8")


def _seed_offline_bound_agent(
    env: BoundPair,
    name: str,
    *,
    older_location: str | None,
) -> SeededBoundAgent:
    source = env.pair.source
    staging = Path(tempfile.mkdtemp(prefix=f"seed-{name}-", dir=env.pair.root))
    current_session = str(uuid.uuid4())
    home = agent_home(source, name)
    workspace = home / "workspace"
    current_bytes = _transcript_bytes(current_session, workspace, "current")
    seed_committed_session(
        env.pair, staging, name, current_session, current_bytes
    )
    (workspace / "payload.bin").write_bytes(os.urandom(PAYLOAD))
    (workspace / "notes.txt").write_text(
        f"teleport conversation fixture for {name}\n", encoding="utf-8"
    )
    (current_path,) = (home / "model-launch").rglob(f"{current_session}.jsonl")
    _, binding_ref = _binding(source, name, CURRENT_MODEL)
    current_root = current_path.parents[3]

    older_session: str | None = None
    older_path: Path | None = None
    older_bytes: bytes | None = None
    if older_location == "sibling":
        earlier_spec = HarnessLaunchSpec(
            "claude",
            name,
            True,
            cwd=str(workspace),
            model=EARLIER_MODEL,
            model_binding={"bindingRef": binding_ref, "bindingRevision": 1},
        )
        earlier_root = binding_directory(earlier_spec, home)
        assert earlier_root != current_root
        assert earlier_root.parent == current_root.parent == home / "model-launch"
        older_session = str(uuid.uuid4())
        older_bytes = _transcript_bytes(older_session, workspace, "older-sibling")
        older_path = claude_session_target_in_session_root(
            earlier_root / "claude/projects", str(workspace), older_session
        )
        write_private_file_atomic(older_path, older_bytes)
    elif older_location == "same":
        older_session = str(uuid.uuid4())
        older_bytes = _transcript_bytes(older_session, workspace, "older-same-dir")
        older_path = current_path.with_name(f"{older_session}.jsonl")
        write_private_file_atomic(older_path, older_bytes)
    elif older_location is not None:
        raise ValueError(f"unexpected older_location: {older_location!r}")

    if older_path is not None:
        older_time = current_path.stat().st_mtime - 3600.0
        os.utime(older_path, (older_time, older_time))
        assert older_path.stat().st_mtime_ns < current_path.stat().st_mtime_ns

    return SeededBoundAgent(
        name=name,
        home=home,
        current_session=current_session,
        current_path=current_path,
        current_bytes=current_bytes,
        older_session=older_session,
        older_path=older_path,
        older_bytes=older_bytes,
    )


def _seed_bound_agent(
    env: BoundPair,
    name: str,
    *,
    older_location: str | None,
) -> SeededBoundAgent:
    if user_service_manager() is None:
        return _seed_offline_bound_agent(
            env, name, older_location=older_location
        )
    source = env.pair.source
    ok(source, "agent.create", {"name": name})
    home = agent_home(source, name)
    workspace = home / "workspace"
    (workspace / "payload.bin").write_bytes(os.urandom(PAYLOAD))
    (workspace / "notes.txt").write_text(
        f"teleport conversation fixture for {name}\n", encoding="utf-8"
    )

    cell_rev = _wait_cell_revision(source, name)
    binding_rev = 0
    older_session: str | None = None
    older_path: Path | None = None
    older_bytes: bytes | None = None
    earlier_root: Path | None = None

    if older_location == "sibling":
        earlier_binding, cell_rev = _configure_model(
            source,
            name,
            model=EARLIER_MODEL,
            operation_id=f"cfg-earlier-{name}",
            binding_revision=binding_rev,
            cell_revision=cell_rev,
        )
        binding_rev = int(earlier_binding["bindingRevision"])
        earlier_spec = HarnessLaunchSpec(
            "claude",
            name,
            True,
            cwd=str(workspace),
            model=EARLIER_MODEL,
            model_binding={
                "bindingRef": earlier_binding["bindingRef"],
                "bindingRevision": earlier_binding["bindingRevision"],
            },
        )
        earlier_root = binding_directory(earlier_spec, home)
        older_session = str(uuid.uuid4())
        older_bytes = _transcript_bytes(older_session, workspace, "older-sibling")
        older_path = claude_session_target_in_session_root(
            earlier_root / "claude/projects", str(workspace), older_session
        )
        write_private_file_atomic(older_path, older_bytes)

    current_binding, _ = _configure_model(
        source,
        name,
        model=CURRENT_MODEL,
        operation_id=f"cfg-current-{name}",
        binding_revision=binding_rev,
        cell_revision=cell_rev,
    )
    current_spec = HarnessLaunchSpec(
        "claude",
        name,
        True,
        cwd=str(workspace),
        model=CURRENT_MODEL,
        model_binding={
            "bindingRef": current_binding["bindingRef"],
            "bindingRevision": current_binding["bindingRevision"],
        },
    )
    current_root = binding_directory(current_spec, home)

    if older_location == "sibling":
        assert earlier_root is not None and earlier_root != current_root
        assert earlier_root.parent == current_root.parent == home / "model-launch"
    elif older_location == "same":
        older_session = str(uuid.uuid4())
        older_bytes = _transcript_bytes(older_session, workspace, "older-same-dir")
        older_path = claude_session_target_in_session_root(
            current_root / "claude/projects", str(workspace), older_session
        )
        write_private_file_atomic(older_path, older_bytes)
    elif older_location is not None:
        raise ValueError(f"unexpected older_location: {older_location!r}")

    current_session = str(uuid.uuid4())
    current_bytes = _transcript_bytes(current_session, workspace, "current")
    current_path = claude_session_target_in_session_root(
        current_root / "claude/projects", str(workspace), current_session
    )
    write_private_file_atomic(current_path, current_bytes)

    if older_path is not None:
        if older_location == "same":
            assert older_path.parent == current_path.parent
        older_time = current_path.stat().st_mtime - 3600.0
        os.utime(older_path, (older_time, older_time))
        assert older_path.stat().st_mtime_ns < current_path.stat().st_mtime_ns

    _pin_session(env.sessions_file, home, current_session)
    started = ok(
        source,
        "agent.start",
        {
            "name": name,
            "harness": "claude",
            "cwd": str(workspace),
        },
    )
    assert started.get("accepted") is True, started
    assert wait_policy_settled(source, name), f"{name} never settled its member policy"
    assert wait_running(source, name), f"{name} never reported running on the source"
    assert _wait_session_ref(source, name, current_session), (
        f"{name} never recorded session_ref {current_session}: "
        f"{desired_harness(source, name)}"
    )
    return SeededBoundAgent(
        name=name,
        home=home,
        current_session=current_session,
        current_path=current_path,
        current_bytes=current_bytes,
        older_session=older_session,
        older_path=older_path,
        older_bytes=older_bytes,
    )


def _find_conversation(
    daemon: IsolatedDaemon, actor: str, session_id: str
) -> list[Path]:
    root = agent_home(daemon, actor)
    if not root.exists():
        return []
    return sorted(root.rglob(f"{session_id}.jsonl"))


def _assert_move_refused_and_older_kept(
    pair: Pair, seeded: SeededBoundAgent
) -> None:
    assert seeded.older_session is not None
    assert seeded.older_path is not None
    assert seeded.older_bytes is not None

    source_home = seeded.home
    target_home = agent_home(pair.target, seeded.name)
    older_rel = seeded.older_path.relative_to(source_home).as_posix()
    current_rel = seeded.current_path.relative_to(source_home).as_posix()

    assert seeded.older_path.is_file() and seeded.older_path.read_bytes() == seeded.older_bytes
    assert seeded.current_path.is_file() and seeded.current_path.read_bytes() == seeded.current_bytes
    expect_running = user_service_manager() is not None
    if expect_running:
        assert running(pair.source, seeded.name), connector(pair.source, seeded.name)
    pid_before = _pid(pair.source, seeded.name)
    if expect_running:
        assert pid_before is not None
    desired_before = desired_harness(pair.source, seeded.name)
    assert desired_before is not None and desired_before["session_ref"] == seeded.current_session
    source_uri = agent_rows(pair.source)[seeded.name]
    source_binding = _binding(pair.source, seeded.name, CURRENT_MODEL)
    before_digest = tree_digest(source_home)

    document = teleport(pair.source, seeded.name, TARGET_NODE)

    source_current = _find_conversation(pair.source, seeded.name, seeded.current_session)
    target_current = _find_conversation(pair.target, seeded.name, seeded.current_session)
    source_older = _find_conversation(pair.source, seeded.name, seeded.older_session)
    target_older = _find_conversation(pair.target, seeded.name, seeded.older_session)

    source_current_rel = [p.relative_to(source_home).as_posix() for p in source_current]
    target_current_rel = [p.relative_to(target_home).as_posix() for p in target_current]
    source_older_rel = [p.relative_to(source_home).as_posix() for p in source_older]
    target_older_rel = [p.relative_to(target_home).as_posix() for p in target_older]

    if "error" not in document:
        locations = (
            f"conversation locations after move of {seeded.name}:\n"
            f"  current ({seeded.current_session}.jsonl): "
            f"source={source_current_rel} target={target_current_rel}\n"
            f"  older   ({seeded.older_session}.jsonl): "
            f"source={source_older_rel} target={target_older_rel}"
        )
        print(locations, flush=True)
        assert source_current_rel == [], (
            f"unexpected current conversation left on source after move: {locations}"
        )
        assert (
            len(target_current) == 1
            and target_current[0].read_bytes() == seeded.current_bytes
        ), f"current conversation did not land intact on target: {locations}"
        assert (
            not seeded.older_path.exists()
            and source_older_rel == []
            and target_older_rel == []
        ), f"move succeeded without losing older conversation as expected: {locations}"
        raise AssertionError(
            f"expected teleport.run to refuse moving {seeded.name!r} so older "
            f"conversation {older_rel} is preserved, but the move succeeded and "
            "the older conversation file is GONE from BOTH machines: "
            f"on source={source_older_rel} (source home exists={source_home.exists()}, "
            f"older file exists={seeded.older_path.exists()}), "
            f"on target={target_older_rel} (target only has current={target_current_rel}); "
            f"reply={document}"
        )

    error = document.get("error")
    assert isinstance(error, dict), document
    assert error["code"] == "TELEPORT_RUNTIME_UNSUPPORTED", error
    assert seeded.older_path.name in error["message"], error
    assert "copy" in error["message"].lower(), error

    if expect_running:
        assert running(pair.source, seeded.name), connector(pair.source, seeded.name)
        assert _pid(pair.source, seeded.name) == pid_before
    desired = desired_harness(pair.source, seeded.name)
    assert desired == desired_before, (desired, desired_before)

    assert seeded.older_path.is_file()
    assert seeded.older_path.read_bytes() == seeded.older_bytes
    assert seeded.current_path.is_file()
    assert seeded.current_path.read_bytes() == seeded.current_bytes
    assert source_older_rel == [older_rel]
    assert source_current_rel == [current_rel]
    assert target_older_rel == []
    assert target_current_rel == []
    assert tree_digest(source_home) == before_digest
    assert _binding(pair.source, seeded.name, CURRENT_MODEL) == source_binding
    assert agent_rows(pair.source).get(seeded.name) == source_uri
    assert seeded.name not in agent_rows(pair.target)
    assert not target_home.exists()
    assert staging_entries(pair.target) == []
    assert pair.stub_calls() == []


def test_move_refuses_when_older_conversation_is_in_sibling_model_launch_directory(
    bound_pair: BoundPair,
) -> None:
    seeded = _seed_bound_agent(
        bound_pair, "tp-conv-sibling", older_location="sibling"
    )
    _assert_move_refused_and_older_kept(bound_pair.pair, seeded)


def test_move_refuses_when_older_conversation_is_in_same_model_launch_directory(
    bound_pair: BoundPair,
) -> None:
    seeded = _seed_bound_agent(
        bound_pair, "tp-conv-same", older_location="same"
    )
    _assert_move_refused_and_older_kept(bound_pair.pair, seeded)


def test_move_succeeds_when_bound_agent_has_only_one_conversation(
    bound_pair: BoundPair,
) -> None:
    pair = bound_pair.pair
    seeded = _seed_bound_agent(bound_pair, "tp-conv-single", older_location=None)
    assert list((seeded.home / "model-launch").rglob("*.jsonl")) == [
        seeded.current_path
    ]
    before = tree_digest(seeded.home)
    source_id, source_ref = _binding(pair.source, seeded.name, CURRENT_MODEL)

    document = teleport(pair.source, seeded.name, TARGET_NODE)

    assert "error" not in document, document
    result = document["result"]
    assert result["ok"] is True, result
    assert result["dryRun"] is False, result
    assert result["agent"] == seeded.name, result
    assert result["from"]["node"] == SOURCE_NODE, result
    assert result["to"]["node"] == TARGET_NODE, result

    target_id, target_ref = _binding(pair.target, seeded.name, CURRENT_MODEL)
    assert target_id != source_id
    assert target_ref != source_ref

    landed = agent_home(pair.target, seeded.name)
    expected_workspace = {
        path.removeprefix("workspace/"): digest
        for path, digest in before.items()
        if path.startswith("workspace/")
    }
    assert tree_digest(landed / "workspace") == expected_workspace

    landed_transcripts = list((landed / "model-launch").rglob("*.jsonl"))
    assert len(landed_transcripts) == 1, landed_transcripts
    assert landed_transcripts[0].name == f"{seeded.current_session}.jsonl"
    assert landed_transcripts[0].read_bytes() == seeded.current_bytes

    assert not running(pair.target, seeded.name), connector(pair.target, seeded.name)
    desired = desired_harness(pair.target, seeded.name)
    assert desired is not None and desired["status"] == "stopped", desired
    assert desired["session_ref"] == seeded.current_session, desired
    assert desired["cwd"] == str(landed / "workspace"), desired

    assert seeded.name not in agent_rows(pair.source)
    assert connector(pair.source, seeded.name) is None
    assert not seeded.home.exists()
    assert staging_entries(pair.target) == []
    assert pair.stub_calls() == []
