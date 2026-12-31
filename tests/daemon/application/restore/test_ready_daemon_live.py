"""A real daemon restarts and serves while four Agent starts hang.

Owner ruling (2026-12-24): an Agent's start or restore is never a condition for
the daemon to serve.  Two real daemon generations share the same on-disk home,
registry, desired state, durable inbox and AF_UNIX IPC server; only the terminal
connector's process boundary is controlled so four ``agy`` starts block on an
event (filling all four restore start threads) while ``healthy`` sorts first and
starts immediately.  A message sent meanwhile is durably queued and retained for
its Agent exactly once.

Decision (#2827, 2026-12-29): the former ``MOBE_BUNDLED_SDK_BOOTSTRAP`` +
``fake_claude_sdk.py`` headless Claude SDK fixture was deleted when headless
mode was retired; this test preserves the exact restart/readiness/inbox
isolation contract on the supported ``agy`` terminal lifecycle path while
keeping the historical node ID for C26/C28 reconciliation.

``_SERVING`` is far below the 60 second start timeout: a daemon that waited for
these starts could not answer inside it.
"""

from __future__ import annotations

import json
import shutil
import socket
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.kernel import secure_private_directory
from tests.daemon.application.restore.test_daemon_restore_gate import _ipc_call
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.support.restore_round import empty_terminal_host
from tests.support.runtime._tmp import mobe_test_tmp_root
from tests.support.runtime.environment import UNIT_USER_ID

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


def _ipc(socket_path: Path, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    response = _ipc_call(socket_path, method, params=params or {}, timeout=_SERVING)
    assert "error" not in response, response
    result = response.get("result")
    assert isinstance(result, dict), response
    return result


def _running(socket_path: Path) -> set[str]:
    rows = _ipc(socket_path, "ps", {})["connectors"]
    return {row["name"] for row in rows if row["running"]}


def _start_generation(home: Path, state: Path, socket_path: Path) -> tuple[DaemonApplication, threading.Thread, list[BaseException]]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        listen = f"tcp/127.0.0.1:{probe.getsockname()[1]}"
    app = DaemonApplication(
        state_dir=state,
        socket_path=socket_path,
        node_id="node-live",
        owner="owner-a",
        user_id=UNIT_USER_ID,
        mobe_home=home,
        zenoh_listen=(listen,),
        zenoh_connect=(),
        **daemon_dependencies(),
    )
    app.network_isolated = True
    errors: list[BaseException] = []

    def run() -> None:
        try:
            app.run()
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def ready() -> bool:
        assert not errors, errors
        if not socket_path.exists():
            return False
        try:
            answer = _ipc_call(socket_path, "ping", timeout=2.0)
        except OSError:
            return False
        return bool(answer.get("result", {}).get("running") is True)

    _eventually(ready, "daemon ping")
    return app, thread, errors


def _stop_generation(app: DaemonApplication, thread: threading.Thread, errors: list[BaseException]) -> None:
    app.stop_event.set()
    thread.join(timeout=30.0)
    assert not thread.is_alive(), "daemon outlived stop_event"
    assert not errors, errors


def test_four_hanging_agent_starts_do_not_hold_up_a_restarted_daemon(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = root / "home"
    state = root / "state"
    home.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    socket_path = state / "daemon.sock"
    agy_bin = root / "agy"
    agy_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    agy_bin.chmod(0o700)
    real_which = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda name, *a, **kw: str(agy_bin) if name == "agy" else real_which(name, *a, **kw)
    )

    hang = threading.Event()
    release = threading.Event()
    entered = {name: threading.Event() for name in _STUCK}

    def launch(_connector: Any, spec: Any, channel: Any, *_launch: Any) -> _Process:
        if spec.name in entered and hang.is_set():
            entered[spec.name].set()
            release.wait(timeout=60.0)
        process = _Process()
        process.session_ref = channel.session_ref
        return process

    monkeypatch.setattr(MemberTerminalConnector, "__call__", launch)

    app1: DaemonApplication | None = None
    thread1: threading.Thread | None = None
    errors1: list[BaseException] = []
    app2: DaemonApplication | None = None
    thread2: threading.Thread | None = None
    errors2: list[BaseException] = []
    with empty_terminal_host():
        try:
            app1, thread1, errors1 = _start_generation(home, state, socket_path)
            for name in (*_STUCK, "healthy"):
                work = root / "work" / name
                work.mkdir(parents=True)
                _ipc(socket_path, "agent.create", {"name": name, "cwd": str(work)})
                _ipc(socket_path, "agent.start", {"name": name, "harness": "agy", "cwd": str(work)})
            assert {*_STUCK, "healthy"} <= _running(socket_path)
            _stop_generation(app1, thread1, errors1)
            app1 = thread1 = None

            hang.set()
            began = time.monotonic()
            app2, thread2, errors2 = _start_generation(home, state, socket_path)
            serving = time.monotonic() - began
            assert serving < _SERVING, f"the restarted daemon served after {serving:.1f} s"

            for name in _STUCK:
                assert entered[name].wait(_SERVING), f"{name} did not occupy a restore thread"
            listed = {row["actor"] for row in _ipc(socket_path, "agent.list", {})["agents"]}
            assert {*_STUCK, "healthy"} <= listed
            sent = _ipc(
                socket_path,
                "message.send",
                {"from": "user:owner-a", "to": [_STUCK[0]], "summary": "hello-while-starting", "message": "hello"},
            )
            assert [row["accepted"] for row in sent["deliveries"]] == [True]
            _eventually(lambda: "healthy" in _running(socket_path), "the healthy Agent's return")
            assert _ipc(socket_path, "agent.stop", {"name": "healthy"})["ok"]
            assert not {*_STUCK, "healthy"} & _running(socket_path)
            assert time.monotonic() - began < 2 * _SERVING, "the starts may have timed out already"

            release.set()
            _eventually(lambda: set(_STUCK) <= _running(socket_path), "the Agents' return")
            stuck_uri = app2.agents.require(_STUCK[0]).uri
            pending = app2._inbox.pending_messages(stuck_uri)
            assert sum(
                item.summary == "hello-while-starting"
                and json.loads(item.payload.decode("utf-8")).get("message") == "hello"
                for item in pending
            ) == 1
            assert _ipc(socket_path, "agent.stop", {"name": _STUCK[0]})["ok"]
            assert sum(
                item.summary == "hello-while-starting"
                and json.loads(item.payload.decode("utf-8")).get("message") == "hello"
                for item in app2._inbox.pending_messages(stuck_uri)
            ) == 1
        finally:
            release.set()
            if app1 is not None and thread1 is not None:
                _stop_generation(app1, thread1, errors1)
            if app2 is not None and thread2 is not None:
                _stop_generation(app2, thread2, errors2)
