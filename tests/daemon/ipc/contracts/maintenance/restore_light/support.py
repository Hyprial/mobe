# Decision record:
# - Isolated producer and local IPC wire fixtures for ping and shutdown cover
#   serving DaemonApplication (restoring, serving, reconciled) and ownerless
#   BootstrapDispatcher / BootstrapWireHost under short resolved temp roots.
# - Local IPC raw framing uses mobe.kernel.connect_local_ipc rather than
#   platform-specific socket families so tests remain portable and isolated.
"""Isolated producer and wire fixtures for restore-light ping and shutdown tests."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    WIRE_POLICY,
    BootstrapDispatcher,
)
from mobe.core.app.application.onboarding.bootstrap.wire import BootstrapWireHost
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    MemoryDeliveryTransport,
)
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.identity import AuthProfile
from mobe.kernel import connect_local_ipc, daemon_request_once
from tests.support.actor_hosts import new_actor_host
from tests.support.application_port.daemon import FakeDaemonPort
from tests.support.runtime._tmp import mobe_test_tmp_root
from tests.support.runtime.environment import home_with_node_id

RESTORE_LIGHT_METHODS = ("ping", "shutdown")

COMMON_PING_KEYS = frozenset(
    {
        "running",
        "pid",
        "epoch",
        "version",
        "nodeId",
        "owner",
        "socket",
        "phase",
        "restorePending",
    }
)

SERVING_ONLY_PING_KEYS = frozenset(
    {
        "identityMode",
        "identityIssuer",
        "storageHealth",
        "zenoh",
        "forwarding",
    }
)

SERVING_PING_KEYS = COMMON_PING_KEYS | SERVING_ONLY_PING_KEYS

SHUTDOWN_RESULT_KEYS = frozenset(
    {
        "ok",
        "stopping",
        "pid",
        "epoch",
        "stateDir",
        "lockPath",
    }
)

INVALID_EXPECTED_EPOCHS: tuple[Any, ...] = (None, "", 1, True, False, [], {})
NON_OBJECT_PARAMS: tuple[Any, ...] = ([], "bad", 123, True)
LEGACY_EXTENSION_PARAMS: dict[str, Any] = {
    "legacyExtension": {"any": [None, True, 3, "value"]},
    "waitSeconds": 900,
}
UNRELATED_RESTORE_BLOCKED_METHODS = (
    "ps",
    "top.snapshot",
    "agent.list",
    "message.query",
    "message.send",
    "daemon.status",
)


class _ForbiddenTouch:
    """Raises immediately if a lightweight handler touches heavyweight state."""

    def __init__(self, label: str) -> None:
        self._label = label

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(
            f"lightweight handler unexpectedly accessed {self._label}.{name}"
        )


class _FakeHarnesses:
    def status(self) -> tuple[()]:
        return ()


class _FakePresence:
    def online_actors(self) -> tuple[()]:
        return ()

    def actor_online(self, actor: str) -> bool:
        del actor
        return False

    def online_mailboxes(self) -> tuple[()]:
        return ()


class _NullInboxEvents:
    def publish(self, event: object) -> None:
        del event


class _IdleRuntime:
    def on_timer(self, observed_at_ms: int | None = None) -> Any:
        del observed_at_ms
        return SimpleNamespace(
            harness_restarts=0,
            inbox_results=0,
            inbox_pruned=0,
            inbox_pruned_items=(),
        )

    def stop(self) -> None:
        return None


class BlockedRestore:
    """Blocks adapter restore until released or stop_event is set."""

    def __init__(self, app: DaemonApplication) -> None:
        self._app = app
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def __call__(self) -> None:
        self.started.set()
        while not self.release.is_set() and not self._app.stop_event.is_set():
            time.sleep(0.01)
        self.finished.set()


class MinimalRestoreRouter(_IpcDispatchMixin, FakeDaemonPort):
    """Minimal router stand-in without business services for early-dispatch checks."""

    def __init__(self, *, restoring: bool = True, epoch: str = "epoch-min") -> None:
        self.epoch = epoch
        self.node_id = "node-min"
        self.owner = "user:owner-min"
        self.identity_mode = "local"
        self.identity_issuer = None
        self.socket_path = Path("/tmp/minimal-daemon.sock")
        self.state_dir = Path("/tmp/minimal-state")
        self.zenoh_listen: tuple[str, ...] = ()
        self.zenoh_connect: tuple[str, ...] = ()
        self._restore_done = threading.Event()
        if not restoring:
            self._restore_done.set()
        self._readiness_first_round = threading.Event()
        self.stops: list[str] = []

    def is_restore_complete(self) -> bool:
        return self._restore_done.is_set()

    def _storage_health_status(self) -> dict[str, Any]:
        return {
            "healthy": True,
            "checkedAtMs": 1_000,
            "observedAtMs": 1_000,
            "ageMs": 0,
            "stale": False,
            "lastError": None,
        }

    def _zenoh_session_status(self) -> dict[str, Any]:
        return {
            "state": "unknown",
            "observedAtMs": None,
            "ageMs": None,
            "stale": True,
            "expired": True,
            "lastError": None,
            "refreshQueued": False,
            "refreshOperationId": None,
            "refreshState": "idle",
        }

    def _network_isolation_status(self) -> dict[str, Any]:
        return {
            "requested": False,
            "effective": False,
            "checks": {
                "endpointsLoopbackOnly": True,
                "listenNotDerived": True,
                "discoveryNotConsulted": True,
                "gossipOff": True,
                "forwardingOff": True,
                "usageFetchOff": True,
            },
        }

    def _forwarding_status_json(self) -> dict[str, Any]:
        return {
            "state": "off",
            "failures": 0,
            "pid": None,
            "policy": {"mode": "off", "source": "default"},
            "counters": {"map_peer_remap": 0},
            "readiness": {
                "sidecar": False,
                "control": False,
                "member": False,
                "zenoh": False,
                "orgfs": False,
                "zenohAcl": "not-implemented-0.5.5.1",
                "completeInterOrgIsolation": False,
                "membershipObservedAtMs": None,
            },
            "exposures": [],
            "connectionTelemetry": {
                "state": "unavailable",
                "reason": "capability-absent",
            },
        }

    def _request_stop(self, source: str, signal_number: int | None = None) -> None:
        del signal_number
        self.stops.append(source)


class _BootstrapOnboardingApp(_OnboardingAssemblyMixin):
    pass


def _short_tmp_dir(prefix: str) -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix, dir=mobe_test_tmp_root())).resolve()


def _bootstrap_gateway_options() -> dict[str, Any]:
    return {
        "profile_resolver": lambda _: AuthProfile(
            "https://issuer.example.test", "test-client"
        ),
        "provisioner": SimpleNamespace(
            ensure=lambda **_: SimpleNamespace(device_id="isolated-device")
        ),
    }


def make_isolated_app(
    root: Path,
    *,
    owner: str = "restore-light-owner",
    node_id: str = "restore-light-node",
    identity_settings: Mapping[str, Any] | None = None,
    poison_heavy_state: bool = False,
) -> DaemonApplication:
    """Create an isolated DaemonApplication under ``root`` without starting threads."""

    state = root / "state"
    state.mkdir(parents=True, exist_ok=True)
    home = root / "home"
    home.mkdir(mode=0o700, exist_ok=True)
    if identity_settings is not None:
        (home / "settings.json").write_text(
            json.dumps(dict(identity_settings)), encoding="utf-8"
        )
    app = DaemonApplication(
        state_dir=state,
        socket_path=state / "daemon.sock",
        owner=owner,
        node_id=node_id,
        mobe_home=home,
        **daemon_dependencies(),
    )
    if poison_heavy_state:
        app._inbox = _ForbiddenTouch("inbox")  # type: ignore[assignment]
        app._harnesses = _ForbiddenTouch("harnesses")  # type: ignore[assignment]
        app._presence = _ForbiddenTouch("presence")  # type: ignore[assignment]
        app.desired_state = _ForbiddenTouch("desired_state")  # type: ignore[assignment]
    return app


@contextmanager
def isolated_app_context(
    *,
    owner: str = "restore-light-owner",
    node_id: str = "restore-light-node",
    identity_settings: Mapping[str, Any] | None = None,
    poison_heavy_state: bool = False,
) -> Iterator[DaemonApplication]:
    root = _short_tmp_dir("mobe-rl-")
    app = make_isolated_app(
        root,
        owner=owner,
        node_id=node_id,
        identity_settings=identity_settings,
        poison_heavy_state=poison_heavy_state,
    )
    try:
        yield app
    finally:
        if poison_heavy_state:
            app._inbox = None
            app._harnesses = None
            app._presence = None
        app._close()
        app._close_home_lease()
        shutil.rmtree(root, ignore_errors=True)


@dataclass
class RunningServingDaemon:
    app: DaemonApplication
    blocked: BlockedRestore
    thread: threading.Thread
    root: Path

    def ask(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float = 2.0,
    ) -> Any:
        return daemon_request_once(
            method,
            dict(params) if params is not None else {},
            socket_path=self.app.socket_path,
            timeout=timeout,
        )

    def raw_request(self, payload: Mapping[str, Any], *, timeout: float = 2.0) -> dict[str, Any]:
        return raw_ipc_request(self.app.socket_path, payload, timeout=timeout)

    def wait_exit(self, timeout: float = 10.0) -> None:
        self.thread.join(timeout=timeout)
        assert not self.thread.is_alive(), "serving daemon thread outlived its stop"


@contextmanager
def running_serving_daemon(
    *,
    release_restore: bool = False,
) -> Iterator[RunningServingDaemon]:
    """Run a real DaemonApplication IPC server with a controllable restore gate."""

    root = _short_tmp_dir("mobe-srv-")
    state = root / "state"
    state.mkdir(parents=True)
    home = root / "home"
    home.mkdir(mode=0o700)
    (state / "desired-state.json.v1").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "asMailbox": False,
                "providers": [],
                "interactiveSessions": [],
            }
        ),
        encoding="utf-8",
    )
    app = DaemonApplication(
        state_dir=state,
        socket_path=state / "daemon.sock",
        owner="restore-light-owner",
        node_id="restore-light-node",
        mobe_home=home,
        **daemon_dependencies(),
    )
    database = root / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database,
        MemoryDeliveryTransport(),
        _NullInboxEvents(),
        actor_host=new_actor_host(),
    )
    app._inbox_coordinator = coordinator
    app._inbox = DeliveryCustodyFacade(coordinator, database)
    app._harnesses = _FakeHarnesses()  # type: ignore[assignment]
    app._presence = _FakePresence()  # type: ignore[assignment]
    app._start_runtime = lambda: setattr(app, "_runtime", _IdleRuntime())  # type: ignore[method-assign]
    blocked = BlockedRestore(app)
    app._register_restore_targets = blocked  # type: ignore[method-assign]
    thread = threading.Thread(target=app.run, daemon=True)
    thread.start()
    assert blocked.started.wait(3.0), "restore never started"
    if release_restore:
        blocked.release.set()
        assert app._restore_done.wait(3.0), "restore gate never opened"
    running = RunningServingDaemon(app=app, blocked=blocked, thread=thread, root=root)
    try:
        yield running
    finally:
        blocked.release.set()
        app.stop_event.set()
        thread.join(timeout=10.0)
        assert not thread.is_alive(), "serving daemon thread outlived cleanup"
        shutil.rmtree(root, ignore_errors=True)


@dataclass
class RunningBootstrapWire:
    host: BootstrapWireHost
    home: Path
    state: Path
    root: Path
    thread: threading.Thread
    outcomes: list[str]

    def ask(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float = 5.0,
    ) -> Any:
        return daemon_request_once(
            method,
            dict(params) if params is not None else {},
            socket_path=self.host.socket_path,
            timeout=timeout,
        )

    def raw_request(self, payload: Mapping[str, Any], *, timeout: float = 5.0) -> dict[str, Any]:
        return raw_ipc_request(self.host.socket_path, payload, timeout=timeout)

    def wait_outcome(self, timeout: float = 5.0) -> str:
        self.thread.join(timeout=timeout)
        assert not self.thread.is_alive(), "bootstrap wire host did not stop"
        assert self.outcomes, "bootstrap wire host returned no outcome"
        return self.outcomes[0]


@contextmanager
def _without_mobe_owner() -> Iterator[None]:
    had_owner = "MOBE_OWNER" in os.environ
    previous = os.environ.pop("MOBE_OWNER", None)
    try:
        yield
    finally:
        if had_owner and previous is not None:
            os.environ["MOBE_OWNER"] = previous
        else:
            os.environ.pop("MOBE_OWNER", None)


@contextmanager
def open_bootstrap_dispatcher() -> Iterator[tuple[BootstrapDispatcher, Path, Path]]:
    root = _short_tmp_dir("mobe-bd-")
    home = root / "home"
    state = home / "state"
    home_with_node_id(home)
    (home / "settings.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    with _without_mobe_owner():
        dispatcher = BootstrapDispatcher.admit(
            app=_BootstrapOnboardingApp(),
            home=home,
            state_dir=state,
            socket_path=state / "daemon.sock",
            policy=WIRE_POLICY,
            gateway_options=_bootstrap_gateway_options(),
        )
        try:
            yield dispatcher, home, state
        finally:
            dispatcher.close()
            shutil.rmtree(root, ignore_errors=True)


@contextmanager
def open_bootstrap_wire(
    *,
    peer_view: Any = None,
    expected_uid: int | None = None,
) -> Iterator[RunningBootstrapWire]:
    root = _short_tmp_dir("mobe-bw-")
    home = root / "home"
    state = home / "state"
    home_with_node_id(home)
    (home / "settings.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    with _without_mobe_owner():
        host = BootstrapWireHost.open(
            home,
            state_dir=state,
            gateway_options=_bootstrap_gateway_options(),
            peer_view=peer_view,
            expected_uid=expected_uid,
        )
        outcomes: list[str] = []
        thread = threading.Thread(target=lambda: outcomes.append(host.serve()), daemon=True)
        thread.start()
        running = RunningBootstrapWire(
            host=host,
            home=home,
            state=state,
            root=root,
            thread=thread,
            outcomes=outcomes,
        )
        try:
            yield running
        finally:
            host.request_stop()
            thread.join(timeout=5.0)
            host.close()
            assert not thread.is_alive(), "bootstrap wire host thread outlived cleanup"
            shutil.rmtree(root, ignore_errors=True)


def raw_ipc_request(
    socket_path: Path,
    payload: Mapping[str, Any],
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Send one version-1 newline-delimited JSON frame via kernel local IPC."""

    encoded = json.dumps(dict(payload), separators=(",", ":")).encode("utf-8") + b"\n"
    with connect_local_ipc(socket_path, timeout) as stream:
        stream.settimeout(timeout)
        stream.sendall(encoded)
        buffer = bytearray()
        while b"\n" not in buffer:
            chunk = stream.recv(65536)
            if not chunk:
                break
            buffer.extend(chunk)
    assert buffer, f"empty reply from {socket_path}"
    line = bytes(buffer.partition(b"\n")[0])
    decoded = json.loads(line.decode("utf-8"))
    assert isinstance(decoded, dict)
    return decoded


def ipc_response_via_timed_handle(
    app: DaemonApplication,
    method: str,
    params: Any = None,
    *,
    request_id: str = "req-1",
) -> dict[str, Any]:
    """Drive the real serving IPC _response -> _timed_handle boundary in-process."""

    frame = json.dumps(
        {
            "version": 1,
            "id": request_id,
            "method": method,
            "params": {} if params is None else params,
        }
    ).encode("utf-8")
    return app._response(frame)


def assert_serving_ping_shape(
    payload: Mapping[str, Any],
    *,
    expected_phase: str,
    expected_restore_pending: bool,
    expected_epoch: str,
    expected_socket: Path,
    expected_node_id: str,
    expected_owner: str | None,
) -> None:
    """Assert the exact serving ping projection contract."""

    assert set(payload) == SERVING_PING_KEYS
    assert payload["running"] is True
    assert payload["pid"] == os.getpid()
    assert payload["epoch"] == expected_epoch
    assert isinstance(payload["version"], str) and payload["version"]
    assert payload["nodeId"] == expected_node_id
    assert payload["owner"] == expected_owner
    assert payload["socket"] == str(expected_socket)
    assert payload["phase"] == expected_phase
    assert payload["restorePending"] is expected_restore_pending
    assert payload["identityMode"] is None or isinstance(payload["identityMode"], str)
    assert payload["identityIssuer"] is None or isinstance(payload["identityIssuer"], str)
    assert isinstance(payload["storageHealth"], dict)
    zenoh = payload["zenoh"]
    assert isinstance(zenoh, dict)
    assert set(zenoh) == {"listen", "connect", "session", "isolated", "isolation"}
    assert isinstance(zenoh["listen"], list)
    assert isinstance(zenoh["connect"], list)
    assert isinstance(zenoh["session"], dict)
    assert isinstance(zenoh["isolated"], bool)
    assert isinstance(zenoh["isolation"], dict)
    assert zenoh["isolated"] is zenoh["isolation"]["effective"]
    assert isinstance(payload["forwarding"], dict)


def assert_bootstrap_ping_shape(
    payload: Mapping[str, Any],
    *,
    expected_epoch: str,
    expected_socket: Path,
) -> None:
    """Assert the exact bootstrap ping projection contract."""

    assert set(payload) == COMMON_PING_KEYS
    assert payload["running"] is True
    assert payload["pid"] == os.getpid()
    assert payload["epoch"] == expected_epoch
    assert isinstance(payload["version"], str) and payload["version"]
    assert isinstance(payload["nodeId"], str) and payload["nodeId"]
    assert payload["owner"] is None
    assert payload["socket"] == str(expected_socket)
    assert payload["phase"] == "bootstrap"
    assert payload["restorePending"] is False


def assert_shutdown_shape(
    payload: Mapping[str, Any],
    *,
    expected_epoch: str,
    expected_state_dir: Path,
) -> None:
    """Assert the exact shutdown acknowledgement shared by serving and bootstrap."""

    assert set(payload) == SHUTDOWN_RESULT_KEYS
    assert payload["ok"] is True
    assert payload["stopping"] is True
    assert payload["pid"] == os.getpid()
    assert payload["epoch"] == expected_epoch
    assert payload["stateDir"] == str(expected_state_dir)
    assert payload["lockPath"] == str(expected_state_dir / "daemon.lock")
