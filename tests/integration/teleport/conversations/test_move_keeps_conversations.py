# Decision record (file header; no inline comments by repository rule):
# - Issue #2673: a move used to export only the recorded session and to delete
#   the source home, so every other conversation under ``model-launch`` was
#   lost.  Both conversations must arrive byte for byte where resume looks.
# - Both daemons come from ``conftest.py``'s ``pair`` fixture: two real
#   ``IsolatedDaemon`` processes joined over real loopback Zenoh, using the
#   real SQLite desired-state and model-binding stores, real agent home, real
#   bundle export/pack/unpack/landing, and real ``teleport.run`` IPC handler,
#   with only external binaries (``ssh``, ``rsync``, ``scp``, ``claude``,
#   ``magpie``) stubbed and ``MOBE_BUNDLED_SDK_BOOTSTRAP`` pointed at
#   ``tests/fixtures/harnesses/fake_claude_sdk.py``.
# - Each agent is seeded on the source daemon through ``seed_committed_session``
#   (as in ``test_logical_model.py``) so no live worker startup or model
#   gateway is needed on any platform.
# - Every network or IPC request has an explicit timeout budget, prints the
#   last 40 lines of the daemon log when it fails or times out, and names the
#   failing step in its assertion message.
"""A move keeps every conversation in model-launch (#2673)."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mobe.core.engine.transfer.archive.session_files import (
    claude_session_target_in_session_root,
)
from mobe.core.runtime.ports.interface import binding_directory
from mobe.kernel import HarnessLaunchSpec, write_private_file_atomic

from ..conftest import (
    SOURCE_NODE,
    TARGET_NODE,
    IsolatedDaemon,
    Pair,
    agent_home,
    agent_rows,
    connector,
    desired_harness,
    request,
    running,
    staging_entries,
    tree_digest,
)
from ..test_logical_model import binding, seed_committed_session

EARLIER_MODEL = "group/earlier"
TELEPORT_REQUEST_SECONDS = 120.0
LOG_TAIL_LINES = 40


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


def _print_daemon_log(
    daemon: IsolatedDaemon, *, step: str, lines: int = LOG_TAIL_LINES
) -> None:
    node = daemon.env.get("MOBE_NODE_ID", daemon.root.name)
    log = daemon.root / "state" / "logs" / "daemon.jsonl"
    try:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError as error:
        tail = [f"<daemon log unreadable at {log}: {error}>"]
    header = f"--- {node} daemon.jsonl (last {lines} lines) at {step} ---"
    print("\n".join([header, *tail]), flush=True)


def _run_seed(
    pair: Pair, root: Path, name: str, session: str, content: bytes
) -> None:
    step = f"seed_committed_session({name})"
    try:
        seed_committed_session(pair, root, name, session, content)
    except BaseException as error:
        _print_daemon_log(pair.source, step=step)
        raise AssertionError(f"step {step} failed: {error}") from error


def _request_teleport(pair: Pair, name: str) -> dict[str, Any]:
    step = f"teleport.run({name} -> {TARGET_NODE})"
    try:
        return request(
            pair.source,
            "teleport.run",
            {"agent": name, "to": TARGET_NODE},
            timeout=TELEPORT_REQUEST_SECONDS,
        )
    except BaseException as error:
        _print_daemon_log(pair.source, step=step)
        _print_daemon_log(pair.target, step=step)
        raise AssertionError(
            f"step {step} failed or timed out after "
            f"{TELEPORT_REQUEST_SECONDS}s: {error}"
        ) from error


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


def _seed_bound_agent(
    pair: Pair,
    tmp_path: Path,
    name: str,
    *,
    older_location: str | None,
) -> SeededBoundAgent:
    current_session = str(uuid.uuid4())
    home = agent_home(pair.source, name)
    workspace = home / "workspace"
    current_bytes = _transcript_bytes(current_session, workspace, "current")
    _run_seed(pair, tmp_path, name, current_session, current_bytes)

    (current_path,) = (home / "model-launch").rglob(f"{current_session}.jsonl")
    _, binding_ref = binding(pair.source, name)
    current_root = current_path.parents[3]
    assert current_root.parent == home / "model-launch"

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
        write_private_file_atomic(
            earlier_root / "claude/settings.json", json.dumps({"model": EARLIER_MODEL}).encode()
        )
    elif older_location == "same":
        older_session = str(uuid.uuid4())
        older_bytes = _transcript_bytes(older_session, workspace, "older-same-dir")
        older_path = current_path.with_name(f"{older_session}.jsonl")
        write_private_file_atomic(older_path, older_bytes)
        assert older_path.parent == current_path.parent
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


def _find_conversation(
    daemon: IsolatedDaemon, actor: str, session_id: str
) -> list[Path]:
    root = agent_home(daemon, actor)
    if not root.exists():
        return []
    return sorted(root.rglob(f"{session_id}.jsonl"))


def _assert_move_keeps_both(pair: Pair, seeded: SeededBoundAgent, model: str) -> None:
    assert seeded.older_session is not None
    document = _request_teleport(pair, seeded.name)
    if "error" in document:
        step = f"teleport.run({seeded.name} -> {TARGET_NODE})"
        _print_daemon_log(pair.source, step=step)
        _print_daemon_log(pair.target, step=step)
        raise AssertionError(f"step {step} failed: {document}")

    landed = agent_home(pair.target, seeded.name)
    workspace = str(landed / "workspace")
    _, target_ref = binding(pair.target, seeded.name)
    for session, content, launch_model in (
        (seeded.current_session, seeded.current_bytes, "group/work"),
        (seeded.older_session, seeded.older_bytes, model),
    ):
        spec = HarnessLaunchSpec(
            "claude", seeded.name, True, cwd=workspace, model=launch_model,
            model_binding={"bindingRef": target_ref, "bindingRevision": 1},
        )
        place = claude_session_target_in_session_root(
            binding_directory(spec, landed) / "claude/projects", workspace, session
        )
        assert _find_conversation(pair.target, seeded.name, session) == [place]
        assert place.read_bytes() == content

    desired = desired_harness(pair.target, seeded.name)
    assert desired is not None and desired["session_ref"] == seeded.current_session
    assert seeded.name not in agent_rows(pair.source)
    assert not seeded.home.exists()
    assert staging_entries(pair.target) == []
    assert pair.stub_calls() == []


def test_move_keeps_older_conversation_in_sibling_model_launch_directory(
    pair: Pair, tmp_path: Path
) -> None:
    seeded = _seed_bound_agent(
        pair, tmp_path, "tp-conv-sibling", older_location="sibling"
    )
    _assert_move_keeps_both(pair, seeded, EARLIER_MODEL)


def test_move_keeps_older_conversation_in_same_model_launch_directory(
    pair: Pair, tmp_path: Path
) -> None:
    seeded = _seed_bound_agent(
        pair, tmp_path, "tp-conv-same", older_location="same"
    )
    _assert_move_keeps_both(pair, seeded, "group/work")


def test_move_succeeds_when_bound_agent_has_only_one_conversation(
    pair: Pair, tmp_path: Path
) -> None:
    seeded = _seed_bound_agent(
        pair, tmp_path, "tp-conv-single", older_location=None
    )
    assert list((seeded.home / "model-launch").rglob("*.jsonl")) == [
        seeded.current_path
    ]
    before = tree_digest(seeded.home)
    source_id, source_ref = binding(pair.source, seeded.name)

    document = _request_teleport(pair, seeded.name)
    if "error" in document:
        step = f"teleport.run({seeded.name} -> {TARGET_NODE})"
        _print_daemon_log(pair.source, step=step)
        _print_daemon_log(pair.target, step=step)
        raise AssertionError(f"step {step} failed: {document}")

    result = document["result"]
    assert result["ok"] is True, result
    assert result["dryRun"] is False, result
    assert result["agent"] == seeded.name, result
    assert result["from"]["node"] == SOURCE_NODE, result
    assert result["to"]["node"] == TARGET_NODE, result

    target_id, target_ref = binding(pair.target, seeded.name)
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
    assert desired_harness(pair.source, seeded.name) is None
    assert connector(pair.source, seeded.name) is None
    assert not seeded.home.exists()
    assert staging_entries(pair.target) == []
    assert pair.stub_calls() == []
