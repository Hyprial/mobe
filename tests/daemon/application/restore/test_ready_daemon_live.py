"""A real daemon process restarts and serves while four Agent starts hang.

Owner ruling (2026-12-24): an Agent's start or restore is never a condition for
the daemon to serve.  The daemon, its state and the worker processes are real;
only the Claude worker program is a double.  After the restart it hangs before
it reports ready, which is what a stalled SDK download looks like.  Four is the
number of start threads, so every one of them is taken; ``healthy`` sorts first
and is restored before them.  A message sent meanwhile is kept and reaches its
Agent exactly once.

``_SERVING`` is far below the 60 second start timeout: a daemon that waited for
these starts could not answer inside it.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mobe.kernel import secure_private_directory
from tests.daemon.channels.mcp.lifecycle.test_mcp_channel_owner_migration_e2e import (
    IsolatedHarness,
)
from tests.support.runtime._tmp import mobe_test_tmp_root

_ROOT = Path(__file__).resolve().parents[4]
_SERVING = 30.0
_STUCK = tuple(f"stuck-{index}" for index in range(4))


def _eventually(predicate: Callable[[], object], what: str, timeout: float = _SERVING) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, f"{what} never happened"
        time.sleep(0.05)


@pytest.fixture
def root() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="mobe-boot-", dir=mobe_test_tmp_root())).resolve()
    secure_private_directory(path, create=True)
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _worker(root: Path) -> Path:
    """The Claude worker double: while ``hang`` exists, all but ``healthy`` hang."""

    program = root / "worker.py"
    program.write_text(
        "import json, os, runpy, time\n"
        "from pathlib import Path\n"
        f"root = Path({str(root)!r})\n"
        "work = Path(json.loads(os.environ['MOBE_AGENT_SDK_OPTIONS'])['cwd'])\n"
        "if work.name != 'healthy' and (root / 'hang').exists():\n"
        "    (root / f'hung-{os.getpid()}').touch()\n"
        "    while (root / 'hang').exists():\n"
        "        time.sleep(0.05)\n"
        "os.environ['FAKE_CLAUDE_LOG'] = str(root / 'commands.jsonl')\n"
        f"runpy.run_path({str(_ROOT / 'tests/fixtures/harnesses/fake_claude_sdk.py')!r},"
        " run_name='__main__')\n",
        encoding="utf-8",
    )
    return program


def _synthetic_credential(agent_home: Path) -> None:
    native = agent_home / "secrets/native/claude"
    native.mkdir(parents=True, exist_ok=True)
    for directory in (native, native.parent, native.parent.parent):
        directory.chmod(0o700)
    credential = native / ".credentials.json"
    credential.write_text("TEST_CLAUDE_CREDENTIAL_NOT_A_SECRET\n")
    credential.chmod(0o600)


def _running(harness: IsolatedHarness) -> set[str]:
    rows = harness.ipc("ps", {})["connectors"]
    return {row["name"] for row in rows if row["running"]}


def _turns_with(root: Path, text: str) -> int:
    log = root / "commands.jsonl"
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return sum('"op":"query"' in line and text in line for line in lines)


def _evidence(root: Path) -> str:
    """The logs' ends; the directory is gone once the test has failed."""

    parts = []
    for name in ("commands.jsonl", "daemon.out", "state/logs/daemon.jsonl"):
        path = root / name
        text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else "absent"
        parts.append(f"--- {name} ---\n{text[-12000:]}")
    return "\n".join(parts)


def test_four_hanging_agent_starts_do_not_hold_up_a_restarted_daemon(root: Path) -> None:
    harness = IsolatedHarness(root)
    harness.write_owner("owner-a")
    (root / "os-home").mkdir()
    harness.environment.update(
        HOME=str(root / "os-home"),
        MOBE_BUNDLED_SDK_BOOTSTRAP=str(_worker(root)),
        UV_CACHE_DIR=str(root / "uv-cache"),
    )
    fake_cli = _ROOT / "tests/daemon/sessions/restart/fake_claude_cli.py"
    harness.pin_harness("claude", [sys.executable, str(fake_cli)])
    try:
        harness.start_daemon()
        for name in (*_STUCK, "healthy"):
            work = root / "work" / name
            work.mkdir(parents=True)
            harness.ipc("agent.create", {"name": name, "cwd": str(work)})
            _synthetic_credential(harness.home / "agents" / name)
            harness.ipc("agent.start", {"name": name, "harness": "claude", "cwd": str(work)})
        assert {*_STUCK, "healthy"} <= _running(harness)
        harness.stop_daemon()

        (root / "hang").touch()
        began = time.monotonic()
        harness.start_daemon()
        serving = time.monotonic() - began
        assert serving < _SERVING, f"the restarted daemon served after {serving:.1f} s"

        _eventually(lambda: len(list(root.glob("hung-*"))) == len(_STUCK), "four hanging starts")
        listed = {row["actor"] for row in harness.ipc("agent.list", {})["agents"]}
        assert {*_STUCK, "healthy"} <= listed
        sent = harness.ipc(
            "message.send",
            {"from": "user:owner-a", "to": [_STUCK[0]], "summary": "hello-while-starting", "message": "hello"},
        )
        assert [row["accepted"] for row in sent["deliveries"]] == [True]
        _eventually(lambda: "healthy" in _running(harness), "the healthy Agent's return")
        assert harness.ipc("agent.stop", {"name": "healthy"})["ok"]
        assert not {*_STUCK, "healthy"} & _running(harness)
        assert time.monotonic() - began < 2 * _SERVING, "the starts may have timed out already"

        (root / "hang").unlink()
        _eventually(lambda: set(_STUCK) <= _running(harness), "the Agents' return")
        _eventually(lambda: _turns_with(root, "hello-while-starting"), "the delivery")
        harness.ipc("agent.stop", {"name": _STUCK[0]})
        assert _turns_with(root, "hello-while-starting") == 1
    except AssertionError as error:
        error.add_note(_evidence(root))
        raise
    finally:
        (root / "hang").unlink(missing_ok=True)
        if harness.daemon is not None:
            harness.stop_daemon()
        harness.stop_private_hc()
