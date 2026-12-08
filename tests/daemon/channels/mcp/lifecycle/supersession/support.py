"""Superseded / orphaned Claude Code Channel stdio children are reaped.

Two failure modes let stale ``python -m mobe.core.edge.api.mcp.entry
claude-channel`` children accumulate and
compete for one actor's inbound delivery ("flap"):

1. Supersede-steal. A stale child that gets fenced and then registers again
   steals the actor back from the live session.

2. Orphan survival. When the parent Claude Code process dies the stdio child
   does NOT reliably see stdin EOF (a real pipe's write end can stay open via an
   inherited fd), so an orphan lingers forever.

The fix, exercised here: a supersede verdict (``SESSION_SUPERSEDED`` -- a
*different* launch owns the actor) is distinct from a plain "not registered"
fence (``STALE_SESSION``); on the supersede verdict the child goes quiet but
never tears itself down. Teardown is driven solely by parent-process liveness
(``os.getppid`` drift), so a restart race can never terminate a child whose
parent is alive.

Decision (2026-11-26): ``_pid_alive`` is ``tests.support.process_table.alive``,
which probes through ``pid_alive`` and treats a zombie (an exited orphan that a
minimal container's pid 1 has not reaped yet) as gone, on POSIX and Windows.

Decision (S9, docs/design/hc-terminal-backend-plan-2026-11-27.md): the channel
speaks member mode only.  The re-register steal daemon (``FakeSupersedeDaemon``),
``_register`` and ``_adapter_for`` went with the legacy registration; the
supersede verdict now comes from the member relay when its current launch
binding changes, and ``_MessageProxy`` answers the ``message.*`` traffic.
"""

from __future__ import annotations

from tests.support.process_table import alive
from tests.support.runtime._tmp import mobe_test_tmp_root

import shutil
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from mobe.core.app import DesiredState
from mobe.core.app.application import DaemonApplication
from mobe.core.app.inbox_watch import InboxWatch, Ok
from mobe.core.app.daemon_wiring import daemon_dependencies as _deep_module_daemon_dependencies


pytestmark = pytest.mark.anyio


def _until(predicate: Any, *, timeout: float = 5.0, interval: float = 0.01) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError("condition was not met within the timeout")


async def _until_async(
    predicate: Any, *, timeout: float = 5.0, interval: float = 0.01
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await anyio.sleep(interval)
    raise AssertionError("async condition was not met within the timeout")


class _FakeStore:
    def __init__(self, state: DesiredState) -> None:
        self._state = state

    def load(self) -> DesiredState:
        return self._state


class _RecordingChannel:
    def __init__(self) -> None:
        self.notifications: list[tuple[str, dict[str, Any]]] = []

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        self.notifications.append((method, params))


class _FakeInbox:
    def pending_messages(self, actor: str) -> tuple[Any, ...]:
        return ()

    def pending_all(self) -> tuple[Any, ...]:
        return ()

    def outbox_count(self) -> int:
        return 0


def _daemon_app(tmp_path: Path, own_daemon_application) -> DaemonApplication:
    app = own_daemon_application(DaemonApplication(
        state_dir=tmp_path,
        socket_path=tmp_path / "daemon.sock",
        node_id="node-1",
    **_deep_module_daemon_dependencies()))
    app._inbox = _FakeInbox()  # type: ignore[assignment]
    app._harnesses = object()  # type: ignore[assignment]
    app._presence = object()  # type: ignore[assignment]
    return app


class _ScriptedAdapter:
    """The adapter surface the loops drive, scripted per operation.

    ``scripts`` maps an inbox-watch op ("register", "refresh", "list",
    "heartbeat", "wait") to the outcomes it returns in order; an exhausted
    script answers Ok.  Waits answer "not held" by default (plain polling).
    """

    def __init__(
        self,
        actor: str,
        *,
        scripts: dict[str, list[Any]] | None = None,
        poll_interval_ms: int = 10,
        heartbeat_interval_ms: int = 10,
    ) -> None:
        self.actor = actor
        self.session_ref = "ref"
        self.watch = InboxWatch(
            poll_interval_ms=poll_interval_ms,
            heartbeat_interval_ms=heartbeat_interval_ms,
        )
        self.scripts = {op: list(outcomes) for op, outcomes in (scripts or {}).items()}
        self.calls: dict[str, int] = {}
        self.stopped = False

    def count(self, op: str) -> int:
        return self.calls.get(op, 0)

    def register_now(self) -> None:
        """Complete one registration without the poll loop (heartbeat tests)."""

        action = self.watch.poll_next(0)
        self.watch.poll_done(action, Ok({"ok": True, "daemonEpoch": "e1"}), 0)  # type: ignore[arg-type]

    async def perform(self, action: Any) -> Any:
        await anyio.sleep(0)
        self.calls[action.op] = self.calls.get(action.op, 0) + 1
        script = self.scripts.get(action.op)
        if script:
            return script.pop(0)
        if action.op == "wait":
            return Ok({"ok": True, "changed": False, "held": False, "daemonEpoch": "e1"})
        if action.op == "list":
            return Ok({"ok": True, "messages": [], "daemonEpoch": "e1"})
        return Ok({"ok": True, "daemonEpoch": "e1"})

    async def apply(self, change: Any, response: dict[str, Any]) -> None:
        pass

    async def report_turns(self, report_ids: tuple[str, ...]) -> dict[str, Any]:
        return {"ok": True}

    async def stop(self) -> dict[str, Any]:
        self.stopped = True
        return {"ok": True}


class _MessageProxy:
    """An idle daemon for ``message.*``: empty inbox, no doorbell hold."""

    def __init__(self, *, epoch: str = "epoch-1") -> None:
        self.epoch = epoch
        self.methods: list[str] = []

    async def call(
        self, *, actor: str, session_ref: str, method: str, params: dict[str, Any], mutation: bool
    ) -> dict[str, Any]:
        self.methods.append(method)
        await anyio.sleep(0)
        if method == "message.pending.wait":
            return {"ok": True, "changed": False, "held": False, "daemonEpoch": self.epoch}
        return {"ok": True, "messages": [], "daemonEpoch": self.epoch}


@pytest.fixture
def sock_path() -> Iterator[Path]:
    # AF_UNIX paths are length-capped; pytest tmp_path is too long on macOS.
    directory = Path(tempfile.mkdtemp(dir=mobe_test_tmp_root(), prefix="mobesup"))
    try:
        yield directory / "d.sock"
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _pid_alive(pid: int) -> bool:
    return alive(pid)


__all__ = [
    '_FakeInbox',
    '_FakeStore',
    '_MessageProxy',
    '_RecordingChannel',
    '_ScriptedAdapter',
    '_daemon_app',
    '_pid_alive',
    '_until',
    '_until_async',
    'pytestmark',
    'sock_path',
]


def _register(app: DaemonApplication, session_ref: str) -> None:
    app.handle(
        "session.register",
        {
            "actor": "hq-adjutant",
            "sessionRef": session_ref,
            "cwd": "/work",
            "command": ["claude"],
            "source": "claude-channel",
            "channelConfirmed": True,
        },
    )
