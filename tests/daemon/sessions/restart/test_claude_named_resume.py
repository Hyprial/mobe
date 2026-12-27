"""A session the user named with ``--resume`` is never replaced (#2542).

The real daemon accepts the resume because the transcript is there, then the
worker double loses it and gives Claude's "no such conversation" answer, which
is the only way the replacement evidence can hold during an explicit resume.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from tests.daemon.channels.mcp.lifecycle.test_mcp_channel_owner_migration_e2e import (
    IsolatedHarness,
)

from .test_claude_restart import restart_home

__all__ = ["restart_home"]


def test_named_resume_is_refused_and_leaves_no_new_session(restart_home: Path) -> None:
    harness = IsolatedHarness(restart_home)
    harness.write_owner("owner-a")
    os_home = restart_home / "os-home"
    work = restart_home / "work"
    os_home.mkdir()
    work.mkdir()
    session = str(uuid4())
    capture = restart_home / "options.jsonl"
    agent_home = harness.home / "agents/restart-worker"
    transcript = agent_home / "state/sessions/claude/-work" / f"{session}.jsonl"
    bootstrap = restart_home / "worker.py"
    bootstrap.write_text(
        "import json, os, sys\n"
        "options = json.loads(os.environ['MOBE_AGENT_SDK_OPTIONS'])\n"
        f"with open({str(capture)!r}, 'a') as stream:\n"
        "    stream.write(json.dumps(options) + '\\n')\n"
        f"if os.path.exists({str(transcript)!r}):\n"
        f"    os.remove({str(transcript)!r})\n"
        "print('No conversation found with session ID: ' + options.get('resume', ''), file=sys.stderr)\n"
        "sys.exit(1)\n"
    )
    harness.environment.update(
        HOME=str(os_home),
        MOBE_BUNDLED_SDK_BOOTSTRAP=str(bootstrap),
        UV_CACHE_DIR=str(restart_home / "uv-cache"),
    )
    harness.pin_harness("claude", [sys.executable, str(Path(__file__).with_name("fake_claude_cli.py"))])
    try:
        harness.start_daemon()
        harness.ipc("agent.create", {"name": "restart-worker", "cwd": str(work)})
        credential = agent_home / "secrets/native/claude/.credentials.json"
        credential.parent.mkdir(parents=True, exist_ok=True)
        for directory in (credential.parent, credential.parent.parent, credential.parent.parent.parent):
            directory.chmod(0o700)
        credential.write_text("TEST_CLAUDE_CREDENTIAL_NOT_A_SECRET\n")
        credential.chmod(0o600)
        transcript.parent.mkdir(parents=True)
        transcript.write_text("{}\n")
        transcript.chmod(0o600)
        for directory in list(transcript.parents)[:4]:
            directory.chmod(0o700)

        with pytest.raises((AssertionError, TimeoutError)) as refused:
            harness.ipc(
                "agent.start",
                {"name": "restart-worker", "harness": "claude", "cwd": str(work), "sessionRef": session},
            )

        assert capture.exists(), refused.value
        assert not transcript.exists()
        assert "sessionId" not in capture.read_text()
        assert not (agent_home / "state/replaced-claude-sessions.jsonl").exists()
    finally:
        harness.stop_daemon()


def test_restart_with_a_missing_session_is_visible_in_agent_list(restart_home: Path) -> None:
    harness = IsolatedHarness(restart_home)
    harness.write_owner("owner-a")
    os_home = restart_home / "os-home"
    work = restart_home / "work"
    os_home.mkdir()
    work.mkdir()
    agent_home = harness.home / "agents/restart-worker"
    bootstrap = restart_home / "worker.py"
    bootstrap.write_text(
        "import json, os, sys\n"
        "options = json.loads(os.environ['MOBE_AGENT_SDK_OPTIONS'])\n"
        "resume = options.get('resume')\n"
        "if resume is not None:\n"
        "    print('No conversation found with session ID: ' + resume, file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "print(json.dumps({'type': 'ready', 'sessionId': options['sessionId']}), flush=True)\n"
        "sys.stdin.readline()\n"
    )
    harness.environment.update(
        HOME=str(os_home),
        MOBE_BUNDLED_SDK_BOOTSTRAP=str(bootstrap),
        UV_CACHE_DIR=str(restart_home / "uv-cache"),
    )
    harness.pin_harness("claude", [sys.executable, str(Path(__file__).with_name("fake_claude_cli.py"))])

    def row() -> dict[str, object]:
        [found] = [a for a in harness.ipc("agent.list", {})["agents"] if a["actor"] == "restart-worker"]
        return found

    try:
        harness.start_daemon()
        harness.ipc("agent.create", {"name": "restart-worker", "cwd": str(work)})
        credential = agent_home / "secrets/native/claude/.credentials.json"
        credential.parent.mkdir(parents=True, exist_ok=True)
        for directory in (credential.parent, credential.parent.parent, credential.parent.parent.parent):
            directory.chmod(0o700)
        credential.write_text("TEST_CLAUDE_CREDENTIAL_NOT_A_SECRET\n")
        credential.chmod(0o600)
        harness.ipc("agent.start", {"name": "restart-worker", "harness": "claude", "cwd": str(work)})
        old = row()["lastSessionId"]
        assert old and "restoreStatus" not in row()
        harness.stop_daemon()
        harness.start_daemon()

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            seen = row()
            if seen.get("restoreStatus") == "new-session":
                break
            time.sleep(0.1)

        assert seen.get("restoreStatus") == "new-session", seen
        record = agent_home / "state/replaced-claude-sessions.jsonl"
        [entry] = [json.loads(line) for line in record.read_text().splitlines()]
        assert entry["missingSessionId"] == old != entry["sessionId"]
        connectors = harness.ipc("ps", {})["connectors"]
        assert [c.get("restoreStatus") for c in connectors if c["name"] == "restart-worker"] == ["new-session"]
    finally:
        harness.stop_daemon()
