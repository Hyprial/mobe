"""Seam tests for bootstrap wire preauthorization of daemon proxy settings."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application.onboarding import current_onboarding_context
from mobe.core.app.application.onboarding.bootstrap import dispatcher as dispatcher_module
from mobe.core.app.application.onboarding.bootstrap import wire as wire_module
from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    BOOTSTRAP_CALLABLE_METHODS,
)
from mobe.core.app.application.onboarding.bootstrap.peer import own_uid
from mobe.core.app.application.onboarding.bootstrap.wire import (
    BootstrapWireHost,
    _WireApplication,
)
from mobe.core.app.terminals import private_core_hosts_peer
from mobe.core.app.terminals import topology as topology_module
from mobe.core.edge.api import request_catalog
from mobe.core.edge.api.ipc import router as router_module
from mobe.core.edge.api.request_catalog.registry import BoundMethod, MethodRegistry
from mobe.kernel import (
    DaemonRequestError,
    IdempotencySpec,
    LocalIpcPeer,
    MethodError,
    MethodSpec,
    hc_core_socket_path,
    ipc_errors,
)
from tests.daemon.onboarding.wire.wire_support import gateway_options
from tests.support.runtime.environment import home_with_node_id

OPERATOR_PID = 41003
MANAGED_PID = 42005


class _MemoryStream:
    """In-memory LocalIpcStream stand-in that exercises _serve_connection without sockets."""

    def __init__(self, frame: bytes) -> None:
        self._chunks = [frame]
        self.written: list[bytes] = []
        self.closed = False

    def __enter__(self) -> _MemoryStream:
        return self

    def __exit__(self, *_error: object) -> None:
        self.close()

    def settimeout(self, _seconds: float | None) -> None:
        pass

    def recv(self, size: int) -> bytes:
        if not self._chunks:
            return b""
        chunk = self._chunks.pop(0)
        if len(chunk) > size:
            self._chunks.insert(0, chunk[size:])
            return chunk[:size]
        return chunk

    def send_response(
        self,
        frame: bytes,
        *,
        timeout: float,
        poll_interval: float,
        should_stop: Any,
    ) -> bool:
        del timeout, poll_interval, should_stop
        self.written.append(frame)
        return True

    def close(self) -> None:
        self.closed = True


def _wire_request(method: str, params: dict[str, Any] | None = None, **extra: Any) -> bytes:
    payload: dict[str, Any] = {
        "version": 1,
        "id": "req-1",
        "method": method,
        "params": {} if params is None else params,
        **extra,
    }
    return json.dumps(payload, separators=(",", ":")).encode() + b"\n"


def _method_spec(name: str, *, mutates: bool) -> MethodSpec:
    retry = "never" if mutates else "safe"
    return MethodSpec(
        name=name,
        owner="daemon.proxy",
        mode="unary",
        mutates=mutates,
        retry=retry,
        confirmation="none",
        audience=("local-operator",),
        http_exposed=False,
        idempotency=IdempotencySpec(mode=retry, scope="daemon-home"),
        params_schema={
            "type": "object",
            "properties": {"mode": {"type": "string"}},
            "additionalProperties": False,
        },
        result_schema={
            "type": "object",
            "properties": {
                "method": {"type": "string"},
                "origin": {"type": ["string", "null"]},
                "pid": {"type": ["integer", "null"]},
                "home": {"type": "string"},
            },
            "required": ["method", "origin", "pid", "home"],
            "additionalProperties": False,
        },
        errors=(
            MethodError(
                code=ipc_errors.CALLER_NOT_AUTHORIZED,
                description="Local operator IPC is required.",
            ),
            MethodError(
                code=ipc_errors.INVALID_ARGUMENT,
                description="Invalid proxy settings request.",
            ),
        ),
    )


def _proxy_preauthorize(
    observed: list[tuple[str, str | None, int | None]],
    method: str,
) -> Any:
    def check(
        app: Any,
        params: dict[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> None:
        pid = getattr(getattr(app, "_ipc_peer", None), "pid", None)
        observed.append((method, trusted_message_origin, pid))
        if not app._is_local_operator(params, trusted_message_origin):
            raise DaemonRequestError(
                ipc_errors.CALLER_NOT_AUTHORIZED,
                "local operator IPC is required",
            )

    return check


def _open_seam_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    custom_state: bool = False,
) -> tuple[BootstrapWireHost, Path]:
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    home = tmp_path / "home"
    home_with_node_id(home)
    (home / "settings.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    state_dir = tmp_path / "custom-state" if custom_state else home / "state"
    monkeypatch.setattr(BootstrapWireHost, "_bind", lambda self: None)
    host = BootstrapWireHost.open(
        home,
        state_dir=state_dir,
        gateway_options=gateway_options(),
    )
    return host, wire_module._normalize_bootstrap_path(home)


def _install_seam_registry(
    monkeypatch: pytest.MonkeyPatch,
    *,
    extra_callable: frozenset[str],
    observed_preauth: list[tuple[str, str | None, int | None]],
    observed_handlers: list[tuple[str, str | None, int | None]],
    handler_hook: Any = None,
) -> MethodRegistry:
    def make_handler(method: str) -> Any:
        def handle(
            app: Any,
            params: dict[str, Any],
            *,
            trusted_message_origin: str | None = None,
        ) -> dict[str, Any]:
            del params
            pid = getattr(getattr(app, "_ipc_peer", None), "pid", None)
            observed_handlers.append((method, trusted_message_origin, pid))
            if handler_hook is not None:
                handler_hook(method, app, trusted_message_origin, pid)
            return {
                "method": method,
                "origin": trusted_message_origin,
                "pid": pid,
                "home": str(app.mobe_home),
            }

        return handle

    bindings = [
        BoundMethod(
            _method_spec("daemon.proxy.get", mutates=False),
            make_handler("daemon.proxy.get"),
            preauthorize=_proxy_preauthorize(observed_preauth, "daemon.proxy.get"),
        ),
        BoundMethod(
            _method_spec("daemon.proxy.set", mutates=True),
            make_handler("daemon.proxy.set"),
            preauthorize=_proxy_preauthorize(observed_preauth, "daemon.proxy.set"),
        ),
        BoundMethod(
            _method_spec("daemon.proxy.test", mutates=True),
            make_handler("daemon.proxy.test"),
            preauthorize=_proxy_preauthorize(observed_preauth, "daemon.proxy.test"),
        ),
        BoundMethod(
            _method_spec("daemon.proxy.unrelated", mutates=True),
            make_handler("daemon.proxy.unrelated"),
            preauthorize=_proxy_preauthorize(observed_preauth, "daemon.proxy.unrelated"),
        ),
        BoundMethod(
            _method_spec("onboarding.status", mutates=False),
            make_handler("onboarding.status"),
        ),
    ]
    registry = MethodRegistry.from_bindings(bindings)
    monkeypatch.setattr(request_catalog, "METHOD_REGISTRY", registry)
    monkeypatch.setattr(
        dispatcher_module,
        "BOOTSTRAP_CALLABLE_METHODS",
        BOOTSTRAP_CALLABLE_METHODS | extra_callable,
    )
    return registry


def _send_via_wire(
    host: BootstrapWireHost,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    peer: LocalIpcPeer,
    **extra: Any,
) -> dict[str, Any]:
    stream = _MemoryStream(_wire_request(method, params, **extra))
    assert host._slots.acquire(blocking=False)
    host._serve_connection(stream, peer)
    assert len(stream.written) == 1
    return json.loads(stream.written[0])


def _operator_peer(pid: int | None = OPERATOR_PID) -> LocalIpcPeer:
    return LocalIpcPeer(pid=pid, uid=own_uid(), same_user_enforced=False)


def test_proxy_methods_require_admission_in_both_phases() -> None:
    assert dispatcher_module.LOCAL_OPERATOR_IPC_METHODS == {"daemon.proxy.get", "daemon.proxy.set", "daemon.proxy.test"}
    for name in dispatcher_module.LOCAL_OPERATOR_IPC_METHODS:
        assert name in BOOTSTRAP_CALLABLE_METHODS
        assert request_catalog.METHOD_REGISTRY.get(name).preauthorize is not None


def test_wire_application_binds_admitted_home_and_serving_operator_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host, expected_home = _open_seam_host(tmp_path, monkeypatch, custom_state=True)
    try:
        app = host.dispatcher._app
        assert isinstance(app, _WireApplication)
        assert app.mobe_home == expected_home
        assert _WireApplication._private_core_hosts_peer is private_core_hosts_peer
        monkeypatch.setattr(
            router_module, "process_parent_pid", {OPERATOR_PID: 1}.get
        )
        assert app._is_local_operator({}, "ipc") is False
        app._ipc_peer.pid = OPERATOR_PID
        try:
            assert app._is_local_operator({}, "ipc") is True
            assert app._is_local_operator({}, None) is False
            assert app._is_local_operator({}, "worker") is False
            assert app._is_local_operator({"actor": "agent:a"}, "ipc") is False
            assert app._is_local_operator({"sessionRef": "s1"}, "ipc") is False
            assert app._is_local_operator({"onBehalfOf": "user:u"}, "ipc") is False
            app._ipc_peer.pid = os.getpid()
            assert app._is_local_operator({}, "ipc") is False
        finally:
            del app._ipc_peer.pid
    finally:
        host.close()


@pytest.mark.parametrize("method", ["daemon.proxy.get", "daemon.proxy.set", "daemon.proxy.test"])
def test_wire_propagates_peer_pid_and_ipc_origin_for_proxy_settings_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    observed_preauth: list[tuple[str, str | None, int | None]] = []
    observed_handlers: list[tuple[str, str | None, int | None]] = []
    contexts = []
    _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset(),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
        handler_hook=lambda *_: contexts.append(current_onboarding_context()),
    )
    monkeypatch.setattr(router_module, "process_parent_pid", {OPERATOR_PID: 1}.get)
    host, expected_home = _open_seam_host(tmp_path, monkeypatch)
    try:
        reply = _send_via_wire(host, method, {}, peer=_operator_peer())
        assert reply["result"] == {
            "method": method,
            "origin": "ipc",
            "pid": OPERATOR_PID,
            "home": str(expected_home),
        }
        assert observed_preauth == [(method, "ipc", OPERATOR_PID)]
        assert observed_handlers == [(method, "ipc", OPERATOR_PID)]
        assert contexts == [None if method == "daemon.proxy.test" else host.dispatcher.context]
        assert current_onboarding_context() is None
        assert getattr(host.dispatcher._app._ipc_peer, "pid", None) is None
    finally:
        host.close()


@pytest.mark.parametrize("method", ["onboarding.status", "daemon.proxy.unrelated"])
def test_other_methods_never_receive_ipc_origin_or_peer_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    observed_preauth: list[tuple[str, str | None, int | None]] = []
    observed_handlers: list[tuple[str, str | None, int | None]] = []
    _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset({"daemon.proxy.unrelated"}),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
    )
    monkeypatch.setattr(router_module, "process_parent_pid", {OPERATOR_PID: 1}.get)
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        reply = _send_via_wire(host, method, {}, peer=_operator_peer())
        if method == "onboarding.status":
            assert reply["result"]["origin"] is None
            assert reply["result"]["pid"] is None
            assert observed_handlers == [("onboarding.status", None, None)]
        else:
            assert reply["error"]["code"] == ipc_errors.CALLER_NOT_AUTHORIZED
            assert observed_preauth == [("daemon.proxy.unrelated", None, None)]
            assert observed_handlers == []
    finally:
        host.close()


@pytest.mark.parametrize(
    "params",
    [
        {"actor": "agent:a"},
        {"sessionRef": "session-1"},
        {"onBehalfOf": "user:u"},
    ],
)
def test_delegated_or_claimed_params_refused_before_schema_and_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, params: dict[str, Any]
) -> None:
    observed_preauth: list[tuple[str, str | None, int | None]] = []
    observed_handlers: list[tuple[str, str | None, int | None]] = []
    _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset({"daemon.proxy.get", "daemon.proxy.set"}),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
    )
    monkeypatch.setattr(router_module, "process_parent_pid", {OPERATOR_PID: 1}.get)
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        reply = _send_via_wire(host, "daemon.proxy.set", params, peer=_operator_peer())
        assert reply["error"]["code"] == ipc_errors.CALLER_NOT_AUTHORIZED
        assert observed_handlers == []
    finally:
        host.close()


def test_missing_or_managed_peer_and_forged_wire_fields_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed_preauth: list[tuple[str, str | None, int | None]] = []
    observed_handlers: list[tuple[str, str | None, int | None]] = []
    _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset({"daemon.proxy.get", "daemon.proxy.set"}),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
    )
    monkeypatch.setattr(
        router_module, "process_parent_pid", {OPERATOR_PID: 1, MANAGED_PID: 1}.get
    )
    host, expected_home = _open_seam_host(tmp_path, monkeypatch)
    try:
        missing_pid = LocalIpcPeer(pid=None, uid=None, same_user_enforced=True)
        reply = _send_via_wire(
            host,
            "daemon.proxy.get",
            {},
            peer=missing_pid,
            trusted_message_origin="ipc",
            peer_pid=OPERATOR_PID,
        )
        assert reply["error"]["code"] == ipc_errors.CALLER_NOT_AUTHORIZED

        daemon_self = _send_via_wire(
            host, "daemon.proxy.get", {}, peer=_operator_peer(os.getpid())
        )
        assert daemon_self["error"]["code"] == ipc_errors.CALLER_NOT_AUTHORIZED

        private_socket = hc_core_socket_path(expected_home)
        private_socket.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        private_socket.write_text("", encoding="utf-8")
        unreadable_core = _send_via_wire(
            host, "daemon.proxy.set", {}, peer=_operator_peer(MANAGED_PID)
        )
        assert unreadable_core["error"]["code"] == ipc_errors.CALLER_NOT_AUTHORIZED

        holder_pid = 42001
        server_pid = 42000

        class _StubClient:
            def __init__(self, _socket: Path, timeout: float = 2.0) -> None:
                del timeout

            def server_status(self) -> Any:
                return type(
                    "_Status",
                    (),
                    {
                        "pid": server_pid,
                        "holder": None,
                        "holders": (type("_Holder", (), {"pid": holder_pid})(),),
                    },
                )()

        monkeypatch.setattr(topology_module, "HcClient", _StubClient)
        monkeypatch.setattr(
            topology_module,
            "process_birth_identity",
            {
                server_pid: "birth-server",
                holder_pid: "birth-holder",
                MANAGED_PID: "birth-managed",
                OPERATOR_PID: "birth-operator",
            }.get,
        )
        monkeypatch.setattr(
            topology_module,
            "process_parent_pid",
            {MANAGED_PID: holder_pid, holder_pid: 1, OPERATOR_PID: 1}.get,
        )
        hosted = _send_via_wire(
            host, "daemon.proxy.set", {}, peer=_operator_peer(MANAGED_PID)
        )
        assert hosted["error"]["code"] == ipc_errors.CALLER_NOT_AUTHORIZED
        assert observed_handlers == []
        admitted_outside = _send_via_wire(
            host, "daemon.proxy.get", {}, peer=_operator_peer(OPERATOR_PID)
        )
        assert admitted_outside["result"]["pid"] == OPERATOR_PID
    finally:
        host.close()


def test_direct_invocations_with_none_origin_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed_preauth: list[tuple[str, str | None, int | None]] = []
    observed_handlers: list[tuple[str, str | None, int | None]] = []
    registry = _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset({"daemon.proxy.get", "daemon.proxy.set"}),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
    )
    monkeypatch.setattr(router_module, "process_parent_pid", {OPERATOR_PID: 1}.get)
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        with pytest.raises(DaemonRequestError) as direct_call:
            host.dispatcher.call("daemon.proxy.get", {})
        assert direct_call.value.code == ipc_errors.CALLER_NOT_AUTHORIZED

        with pytest.raises(DaemonRequestError) as direct_registry:
            registry.invoke(
                host.dispatcher._app,
                "daemon.proxy.set",
                {},
                trusted_message_origin=None,
            )
        assert direct_registry.value.code == ipc_errors.CALLER_NOT_AUTHORIZED

        no_peer_reply = json.loads(host._respond(_wire_request("daemon.proxy.get")).frame)
        assert no_peer_reply["error"]["code"] == ipc_errors.CALLER_NOT_AUTHORIZED

        onboarding = host.dispatcher.call(
            "onboarding.status",
            {},
            trusted_message_origin="ipc",
            peer_pid=OPERATOR_PID,
        )
        assert onboarding["origin"] is None
        assert onboarding["pid"] is None
        assert observed_handlers == [("onboarding.status", None, None)]
    finally:
        host.close()


def test_thread_local_peer_cannot_leak_after_success_error_or_across_threads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed_preauth: list[tuple[str, str | None, int | None]] = []
    observed_handlers: list[tuple[str, str | None, int | None]] = []
    entered = threading.Event()
    release = threading.Event()
    other_thread_seen: list[tuple[int | None, bool]] = []
    fail_next = False

    def hook(
        method: str,
        app: Any,
        origin: str | None,
        pid: int | None,
    ) -> None:
        del origin, pid
        if method == "daemon.proxy.get":
            entered.set()
            assert release.wait(5.0)
        elif fail_next:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "synthetic failure")

    _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset({"daemon.proxy.get", "daemon.proxy.set"}),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
        handler_hook=hook,
    )
    monkeypatch.setattr(router_module, "process_parent_pid", {OPERATOR_PID: 1}.get)
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        reply_holder: list[dict[str, Any]] = []

        def run_wire_call() -> None:
            reply_holder.append(
                _send_via_wire(host, "daemon.proxy.get", {}, peer=_operator_peer())
            )

        worker = threading.Thread(target=run_wire_call, daemon=True)
        worker.start()
        assert entered.wait(5.0)
        other_thread_seen.append(
            (
                getattr(host.dispatcher._app._ipc_peer, "pid", None),
                host.dispatcher._app._is_local_operator({}, "ipc"),
            )
        )
        release.set()
        worker.join(5.0)
        assert not worker.is_alive()
        assert reply_holder[0]["result"]["pid"] == OPERATOR_PID
        assert other_thread_seen == [(None, False)]

        fail_next = True
        failed = _send_via_wire(host, "daemon.proxy.set", {}, peer=_operator_peer())
        assert failed["error"]["code"] == ipc_errors.INVALID_ARGUMENT
        assert getattr(host.dispatcher._app._ipc_peer, "pid", None) is None

        follow_up = _send_via_wire(
            host,
            "daemon.proxy.set",
            {},
            peer=LocalIpcPeer(pid=None, uid=None, same_user_enforced=True),
        )
        assert follow_up["error"]["code"] == ipc_errors.CALLER_NOT_AUTHORIZED

        with pytest.raises(DaemonRequestError) as direct:
            host.dispatcher.call("daemon.proxy.get", {})
        assert direct.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    finally:
        host.close()


def test_isolated_serving_operator_cannot_probe(tmp_path, monkeypatch):
    from mobe.core.app.application import DaemonApplication
    from mobe.core.app.configuration.daemon_proxy import DaemonProxy
    from mobe.core.app.daemon_wiring import daemon_dependencies, usage_factory
    from tests.support.runtime._owned_applications import close_application

    monkeypatch.setenv("MOBE_NETWORK_ISOLATED", "1")
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    home_with_node_id(tmp_path / "home")
    monkeypatch.setattr(router_module, "process_parent_pid", {OPERATOR_PID: 1}.get)
    monkeypatch.setattr(DaemonProxy, "test", lambda *_a, **_kw: pytest.fail("probe must not run"))
    state = tmp_path / "state"
    app = DaemonApplication.from_environment(
        state_dir=state, socket_path=state / "daemon.sock",
        usage_factory=usage_factory, **daemon_dependencies(),
    )
    try:
        assert app.network_isolated is True
        app._ipc_peer.pid = OPERATOR_PID
        with pytest.raises(DaemonRequestError) as denied:
            request_catalog.METHOD_REGISTRY.invoke(
                app, "daemon.proxy.test", {"expectedRevision": 0}, trusted_message_origin="ipc"
            )
        assert denied.value.code == ipc_errors.SERVICE_UNAVAILABLE
        with pytest.raises(DaemonRequestError) as blocked:
            app.daemon_proxy.test(expected_revision=0)
        assert blocked.value.code == ipc_errors.SERVICE_UNAVAILABLE
    finally:
        close_application(app)


def test_link_test_does_not_hold_the_onboarding_lock(tmp_path, monkeypatch):
    entered, release, read = threading.Event(), threading.Event(), threading.Event()

    def hook(method, app, origin, pid):
        if method == "daemon.proxy.test":
            entered.set()
            assert release.wait(5)
        elif method == "daemon.proxy.get":
            read.set()

    _install_seam_registry(
        monkeypatch, extra_callable=frozenset(), observed_preauth=[],
        observed_handlers=[], handler_hook=hook,
    )
    monkeypatch.setattr(router_module, "process_parent_pid", {OPERATOR_PID: 1}.get)
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    outcomes = {}

    def call(method):
        outcomes[method] = _send_via_wire(host, method, {}, peer=_operator_peer())

    probe = threading.Thread(target=call, args=("daemon.proxy.test",))
    reader = threading.Thread(target=call, args=("daemon.proxy.get",))
    try:
        probe.start()
        assert entered.wait(2)
        reader.start()
        assert read.wait(1)
    finally:
        release.set()
        probe.join(5)
        if reader.ident is not None:
            reader.join(5)
        host.close()
    assert set(outcomes) == {"daemon.proxy.test", "daemon.proxy.get"}
    assert all(row["result"]["pid"] == OPERATOR_PID for row in outcomes.values())


@pytest.mark.parametrize("method", ["daemon.proxy.get", "daemon.proxy.set", "daemon.proxy.test"])
def test_bootstrap_pipe_proxy_requires_verified_desktop_ancestry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    handlers = []
    _install_seam_registry(
        monkeypatch, extra_callable=frozenset(), observed_preauth=[], observed_handlers=handlers
    )
    parent, desktop, shell = 41004, 41005, 41006
    parents = {OPERATOR_PID: parent, parent: desktop, desktop: shell}
    runtime = tmp_path / "bundle" / "runtime" / "python.exe"
    launcher = tmp_path / "bundle" / "mobe-desktop.exe"
    images = {os.getpid(): runtime, OPERATOR_PID: runtime, parent: runtime, desktop: launcher}
    monkeypatch.setattr(router_module, "process_parent_pid", parents.get)
    monkeypatch.setattr(wire_module.manysys, "process_parent_pid", parents.get)
    monkeypatch.setattr(wire_module.manysys, "windows_process_image_path", images.get)
    monkeypatch.setattr(wire_module.manysys, "desktop_shell_pid", lambda: shell)
    peer = LocalIpcPeer(pid=None, uid=None, same_user_enforced=True, pipe_client_pid=OPERATOR_PID)
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        from mobe.core.app.application import DaemonApplication

        app = host.dispatcher._app
        app._ipc_peer.pid = OPERATOR_PID
        try:
            assert DaemonApplication._is_local_operator(app, {}, "ipc") is False
        finally:
            del app._ipc_peer.pid
        assert _send_via_wire(host, method, {}, peer=peer)["result"]["pid"] == OPERATOR_PID
        assert getattr(host.dispatcher._app._ipc_peer, "pid", None) is None
        assert not getattr(app._ipc_peer, "desktop_proxy", False)
        denied = ipc_errors.CALLER_NOT_AUTHORIZED
        for pid in (OPERATOR_PID, parent, desktop):
            expected = images[pid]
            images[pid] = tmp_path / "elsewhere" / expected.name
            assert _send_via_wire(host, method, {}, peer=peer)["error"]["code"] == denied
            images[pid] = None
            assert _send_via_wire(host, method, {}, peer=peer)["error"]["code"] == denied
            images[pid] = expected
        for invalid in (None, OPERATOR_PID, os.getpid(), shell):
            parents[parent] = invalid
            assert _send_via_wire(host, method, {}, peer=peer)["error"]["code"] == denied
        parents[parent] = desktop
        forged = _send_via_wire(host, method, {"actor": "agent:a"}, peer=peer)
        assert forged["error"]["code"] == denied
        monkeypatch.setattr(wire_module.manysys, "desktop_shell_pid", lambda: None)
        unknown = _send_via_wire(host, method, {}, peer=peer, desktop_shell_pid=shell)
        assert unknown["error"]["code"] == denied
        missing = LocalIpcPeer(pid=None, uid=None, same_user_enforced=True)
        both_missing = _send_via_wire(
            host, method, {}, peer=missing, peer_pid=OPERATOR_PID, desktop_shell_pid=shell
        )
        assert both_missing["error"]["code"] == denied
        assert handlers == [(method, "ipc", OPERATOR_PID)]
    finally:
        host.close()


def test_future_operator_method_cannot_inherit_windows_proxy_admission(tmp_path, monkeypatch):
    method = "daemon.proxy.unrelated"
    preauth, handlers = [], []
    _install_seam_registry(
        monkeypatch, extra_callable=frozenset({method}), observed_preauth=preauth,
        observed_handlers=handlers,
    )
    expanded = dispatcher_module.LOCAL_OPERATOR_IPC_METHODS | {method}
    for module in (dispatcher_module, wire_module):
        monkeypatch.setattr(module, "LOCAL_OPERATOR_IPC_METHODS", expanded)
    shell = 41006
    monkeypatch.setattr(router_module, "process_parent_pid", {OPERATOR_PID: shell}.get)
    monkeypatch.setattr(wire_module.manysys, "desktop_shell_pid", lambda: shell)
    monkeypatch.setattr(wire_module, "proxy_peer_pid", lambda _: OPERATOR_PID)
    pipe = LocalIpcPeer(pid=None, uid=None, same_user_enforced=True, pipe_client_pid=OPERATOR_PID)
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        for peer in (pipe, _operator_peer()):
            reply = _send_via_wire(host, method, {}, peer=peer)
            assert reply["error"]["code"] == ipc_errors.CALLER_NOT_AUTHORIZED
        assert preauth == [(method, "ipc", None), (method, "ipc", OPERATOR_PID)]
        assert handlers == []
    finally:
        host.close()
