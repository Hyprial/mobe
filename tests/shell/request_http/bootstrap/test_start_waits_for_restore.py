"""The normal GUI start reaches ``onboarding.status`` only after the daemon restored.

Decision (boundary-gui-host move-B round 3, t1rd ruling 2026-12-08 on extra
(a)): a GUI start whose freshly launched daemon is still restoring must not exit
with ``BACKEND_UNAVAILABLE``.  The launch hook only waits for "socket bound and
ping answered"; the wait for restore is the launcher admission
(``verify_ready_daemon_waiting``), which runs before the session host exists and
admits a serving daemon only once its ping reports ``restorePending: false``.
The daemon's restore gate refuses every method outside the light set (ping,
shutdown, ``daemon.catalog``) with ``DAEMON_RESTORING`` on the same flag, and the
serving onboarding port is assembled before the accept loop starts.  So the
host's first ``onboarding.status`` meets an open gate, and the
``BACKEND_UNAVAILABLE`` refusal of a restoring daemon is reached only when the
host meets a daemon that admission did not see restoring (a daemon replaced
after admission).

The daemon here is a real ``DaemonApplication`` on a real socket whose adapter
restore is held until the test releases it; admission, the launch hook's
contract and the host are the real code.  Both request paths are recorded with
the daemon's restore flag at the moment of each call.  The daemon's catalog
also reports ``onboarding.status`` as ``not-ready``/``RESTORE_IN_PROGRESS`` until
restore ends; that coupling is kept.  The test daemon has no real storage or
services, so its catalog leaves other routes ``disabled`` or
``SERVICE_NOT_READY`` for reasons unrelated to restore; the admission recorder
marks only those routes available, so the wait observed is the restore wait.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    MemoryDeliveryTransport,
)
from mobe.core.edge.api.ipc.router import _RESTORE_GATE_LIGHT_METHODS
from mobe.gui.request.request_http.bootstrap import gui
from mobe.gui.request.request_http.server import StartupRefusal
from mobe.gui.backend.admission import admit_source
from mobe.gui.errors import GuiError
from mobe.kernel import ipc_errors
from mobe.kernel.impl.ipc import gui_host
from mobe.kernel.impl.ipc.client import daemon_request_once
from tests.support.actor_hosts import new_actor_host
from tests.support.runtime._tmp import mobe_test_tmp_root

OWNER = "restore-owner@example.test"
NODE = "restore-start-node"
RESTORE_IN_PROGRESS = "RESTORE_IN_PROGRESS"


class _Harnesses:
    def status(self) -> tuple[()]:
        return ()


class _Presence:
    def online_actors(self) -> tuple[()]:
        return ()

    def actor_online(self, actor: str) -> bool:
        return False

    def online_mailboxes(self) -> tuple[()]:
        return ()


class _Events:
    def publish(self, _event: object) -> None:
        pass


class _IdleRuntime:
    def on_timer(self, _observed_at_ms: int | None = None) -> Any:
        return type(
            "Outcome",
            (),
            {"harness_restarts": 0, "inbox_results": 0, "inbox_pruned": 0, "inbox_pruned_items": ()},
        )()

    def stop(self) -> None:
        pass


class _HeldRestore:
    """The registration the serving gate waits for, held until released or stopped."""

    def __init__(self, app: DaemonApplication) -> None:
        self._app = app
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self) -> None:
        self.started.set()
        while not self.release.is_set() and not self._app.stop_event.is_set():
            time.sleep(0.01)


class _Daemon:
    """A real daemon over an owned home, started by the launch hook."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
        self.home = root / "home"
        self.home.mkdir(mode=0o700)
        self.state_dir = self.home / "state"
        self.state_dir.mkdir(mode=0o700)
        (self.home / "settings.json").write_text(json.dumps({"version": 1, "owner": OWNER}), encoding="utf-8")
        (self.state_dir / "desired-state.json.v1").write_text(
            json.dumps({"schemaVersion": 1, "asMailbox": False, "providers": [], "interactiveSessions": []}),
            encoding="utf-8",
        )
        self.app = DaemonApplication(
            state_dir=self.state_dir,
            socket_path=self.state_dir / "daemon.sock",
            node_id=NODE,
            mobe_home=self.home,
            **daemon_dependencies(),
        )
        database = root / "inbox.sqlite3"
        coordinator = DeliveryCustodyCoordinator(
            database, MemoryDeliveryTransport(), _Events(), actor_host=new_actor_host()
        )
        self.app._inbox_coordinator = coordinator
        self.app._inbox = DeliveryCustodyFacade(coordinator, database)
        self.app._harnesses = _Harnesses()
        self.app._presence = _Presence()
        monkeypatch.setattr(self.app, "_start_runtime", lambda: setattr(self.app, "_runtime", _IdleRuntime()))
        self.restore = _HeldRestore(self.app)
        monkeypatch.setattr(self.app, "_register_restore_targets", self.restore)
        self.thread: threading.Thread | None = None
        self.calls: list[tuple[str, str, bool]] = []
        self.status_route: list[tuple[bool, str | None, str | None]] = []

    def launch(self) -> None:
        """The launch hook's contract: return once the socket answers ping, restore still running."""

        self.thread = threading.Thread(target=self.app.run, daemon=True)
        self.thread.start()
        assert self.restore.started.wait(10.0), "restore never started"
        ping = daemon_request_once("ping", {}, socket_path=self.app.socket_path, timeout=2.0)
        assert ping["restorePending"] is True

    def recorder(self, path: str, *, routes_ready: bool = False):
        def request(method, params=None, *, socket_path, timeout=None, **extra):
            restored = self.app._restore_done.is_set()
            self.calls.append((path, method, restored))
            answer = daemon_request_once(method, params, socket_path=socket_path, timeout=timeout, **extra)
            if routes_ready and method == "daemon.catalog":
                for entry in answer["methods"]:
                    if entry["name"] == "onboarding.status":
                        self.status_route.append((restored, entry.get("state"), entry.get("reason")))
                    if entry.get("reason") != RESTORE_IN_PROGRESS:
                        entry.update(declared=True, state="available", callable=True, reason=None)
            return answer

        return request

    def stop(self) -> None:
        self.restore.release.set()
        self.app.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=10.0)
            assert not self.thread.is_alive(), "daemon thread outlived its stop"


@pytest.fixture
def daemon(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Daemon]:
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    root = Path(tempfile.mkdtemp(prefix="mobe-gui-restore-", dir=mobe_test_tmp_root()))
    running = _Daemon(monkeypatch, root)
    monkeypatch.setattr(gui_host, "daemon_request_once", running.recorder("host"))
    try:
        yield running
    finally:
        running.stop()
        shutil.rmtree(root, ignore_errors=True)


def _environment(daemon: _Daemon) -> dict[str, str]:
    return {
        "HOME": str(daemon.home.parent / "user"),
        "MOBE_HOME": str(daemon.home),
        "HARNESS_STATE_DIR": str(daemon.state_dir),
        "MOBE_NODE_ID": NODE,
        "MOBE_GUI_BACKEND_DRIVER": "daemon",
    }


def _open_host(admission):
    config = gui.local_gui_config(
        home=admission.home, state_dir=admission.state_dir, socket_path=admission.socket_path
    )
    return gui.open_gui_host(config)


def _status_calls(daemon: _Daemon) -> list[bool]:
    return [restored for path, method, restored in daemon.calls if method == "onboarding.status"]


def test_onboarding_status_is_inside_the_restore_gate() -> None:
    assert "onboarding.status" not in _RESTORE_GATE_LIGHT_METHODS
    assert {"ping", "daemon.catalog"} <= _RESTORE_GATE_LIGHT_METHODS


def test_the_normal_start_asks_onboarding_status_only_after_the_daemon_restored(daemon: _Daemon) -> None:
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 3:
            daemon.restore.release.set()
        time.sleep(seconds)

    admission = admit_source(
        _environment(daemon),
        request_once=daemon.recorder("admission", routes_ready=True),
        ensure_daemon=daemon.launch,
        sleep=sleep,
    )
    assert admission.phase == "serving"
    assert admission.owner == OWNER

    host, config = _open_host(admission)
    try:
        assert host.phase == "serving"
        assert host.owner == OWNER
        assert config.owner == OWNER
    finally:
        host.close()
    assert _status_calls(daemon) and all(_status_calls(daemon))
    assert len(waits) >= 3
    assert ("admission", "ping", False) in daemon.calls
    assert daemon.status_route[-1] == (True, "available", None)
    assert all(reason == RESTORE_IN_PROGRESS for restored, _, reason in daemon.status_route if not restored)


def test_a_daemon_still_restoring_when_the_admission_budget_ends_never_reaches_the_host(daemon: _Daemon) -> None:
    with pytest.raises(GuiError) as refused:
        admit_source(
            _environment(daemon),
            request_once=daemon.recorder("admission", routes_ready=True),
            ensure_daemon=daemon.launch,
            restore_wait=0.5,
        )
    assert (refused.value.code, refused.value.data) == ("GUI_DAEMON_NOT_READY", {"phase": "restoring"})
    assert _status_calls(daemon) == []


def test_only_a_host_that_meets_a_restoring_daemon_without_admission_refuses_backend_unavailable(
    daemon: _Daemon,
) -> None:
    daemon.launch()
    with pytest.raises(ipc_errors.DaemonRestoringError):
        daemon_request_once("onboarding.status", {}, socket_path=daemon.app.socket_path, timeout=2.0)
    with pytest.raises(StartupRefusal) as refused:
        gui.open_gui_host(
            gui.local_gui_config(home=daemon.home, state_dir=daemon.state_dir, socket_path=daemon.app.socket_path)
        )
    assert (refused.value.code, refused.value.exit_code) == ("BACKEND_UNAVAILABLE", 3)
    assert _status_calls(daemon) == [False]
