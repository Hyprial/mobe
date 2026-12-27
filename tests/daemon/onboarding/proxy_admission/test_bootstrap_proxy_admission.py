"""Seam tests for bootstrap wire preauthorization of daemon proxy settings.

Every same-user local peer is the operator (#1637): neither the peer pid, the
Windows pipe client's ancestry nor identity params decide admission.  The wire
still hands the ``ipc`` origin only to the three proxy methods.
"""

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
from mobe.core.edge.api import request_catalog
from mobe.core.edge.api.request_catalog.registry import BoundMethod, MethodRegistry
from mobe.kernel import (
    DaemonRequestError,
    IdempotencySpec,
    LocalIpcPeer,
    MethodError,
    MethodSpec,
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
                "home": {"type": "string"},
            },
            "required": ["method", "origin", "home"],
            "additionalProperties": False,
        },
        errors=(
            MethodError(
                code=ipc_errors.LOCAL_OPERATOR_REQUIRED,
                description="Local operator IPC is required.",
            ),
            MethodError(
                code=ipc_errors.INVALID_ARGUMENT,
                description="Invalid proxy settings request.",
            ),
        ),
    )


def _proxy_preauthorize(
    observed: list[tuple[str, str | None]],
    method: str,
) -> Any:
    def check(
        app: Any,
        params: dict[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> None:
        del app, params
        observed.append((method, trusted_message_origin))
        ipc_errors.require_local_operator(trusted_message_origin, "local operator IPC is required")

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
    observed_preauth: list[tuple[str, str | None]],
    observed_handlers: list[tuple[str, str | None]],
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
            observed_handlers.append((method, trusted_message_origin))
            if handler_hook is not None:
                handler_hook(method, app, trusted_message_origin)
            return {
                "method": method,
                "origin": trusted_message_origin,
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


@pytest.mark.parametrize(
    "method",
    [
        "feed.blocks.publish",
        "feed.blocks.list",
        "service.list",
        "pac.flag.set",
        "pac.flag.reset",
        "pac.graph.activate",
        "pac.graph.close",
        "pac.actor.stop",
        "pac.gc.preview",
        "userKey.sign",
        "userKey.status",
        "userKey.rotate",
        "userKey.revoke",
        "userKey.renew",
        "user.profile.get",
        "user.profile.set",
        "agent.model.configure",
        "agent.model.status",
        "agent.model.cancel",
        "notifications.list",
        "notifications.seen",
        "notifications.status",
        "agent.secret.provider-list",
        "teleport.run",
    ],
)
def test_ownerless_wire_refuses_registered_serving_methods(tmp_path, monkeypatch, method):
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        reply = _send_via_wire(host, method, {}, peer=_operator_peer())
        assert reply["error"] == {
            "code": "ACCOUNT_REQUIRED",
            "message": "this daemon has no account yet; sign in first",
            "data": {"reason": "ACCOUNT_REQUIRED", "phase": "bootstrap", "method": method},
        }
    finally:
        host.close()


def test_wire_application_binds_admitted_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host, expected_home = _open_seam_host(tmp_path, monkeypatch, custom_state=True)
    try:
        app = host.dispatcher._app
        assert isinstance(app, _WireApplication)
        assert app.mobe_home == expected_home
    finally:
        host.close()


@pytest.mark.parametrize("method", ["daemon.proxy.get", "daemon.proxy.set", "daemon.proxy.test"])
def test_wire_propagates_ipc_origin_for_proxy_settings_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    observed_preauth: list[tuple[str, str | None]] = []
    observed_handlers: list[tuple[str, str | None]] = []
    contexts = []
    _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset(),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
        handler_hook=lambda *_: contexts.append(current_onboarding_context()),
    )
    host, expected_home = _open_seam_host(tmp_path, monkeypatch)
    try:
        reply = _send_via_wire(host, method, {}, peer=_operator_peer())
        assert reply["result"] == {
            "method": method,
            "origin": "ipc",
            "home": str(expected_home),
        }
        assert observed_preauth == [(method, "ipc")]
        assert observed_handlers == [(method, "ipc")]
        assert contexts == [None if method == "daemon.proxy.test" else host.dispatcher.context]
        assert current_onboarding_context() is None
    finally:
        host.close()


@pytest.mark.parametrize("method", ["onboarding.status", "daemon.proxy.unrelated"])
def test_other_methods_never_receive_ipc_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    observed_preauth: list[tuple[str, str | None]] = []
    observed_handlers: list[tuple[str, str | None]] = []
    _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset({"daemon.proxy.unrelated"}),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
    )
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        reply = _send_via_wire(host, method, {}, peer=_operator_peer())
        if method == "onboarding.status":
            assert reply["result"]["origin"] is None
            assert observed_handlers == [("onboarding.status", None)]
        else:
            assert reply["error"]["code"] == ipc_errors.LOCAL_OPERATOR_REQUIRED
            assert observed_preauth == [("daemon.proxy.unrelated", None)]
            assert observed_handlers == []
    finally:
        host.close()


@pytest.mark.parametrize(
    "params",
    [
        {"actor": "agent:a"},
        {"sessionRef": "session-1"},
    ],
)
def test_identity_params_pass_admission_and_answer_the_closed_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, params: dict[str, Any]
) -> None:
    observed_preauth: list[tuple[str, str | None]] = []
    observed_handlers: list[tuple[str, str | None]] = []
    _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset(),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
    )
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        reply = _send_via_wire(host, "daemon.proxy.set", params, peer=_operator_peer())
        assert reply["error"]["code"] == ipc_errors.INVALID_ARGUMENT
        assert observed_preauth == [("daemon.proxy.set", "ipc")]
        assert observed_handlers == []
    finally:
        host.close()


def test_writing_for_another_is_refused_before_admission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    observed_preauth: list[tuple[str, str | None]] = []
    observed_handlers: list[tuple[str, str | None]] = []
    _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset(),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
    )
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        reply = _send_via_wire(host, "daemon.proxy.set", {"onBehalfOf": "user:u"}, peer=_operator_peer())
        assert reply["error"]["code"] == ipc_errors.INVALID_ARGUMENT
        assert (observed_preauth, observed_handlers) == ([], [])
    finally:
        host.close()


@pytest.mark.parametrize("method", ["daemon.proxy.get", "daemon.proxy.set", "daemon.proxy.test"])
@pytest.mark.parametrize(
    "peer",
    [
        LocalIpcPeer(pid=MANAGED_PID, uid=own_uid(), same_user_enforced=False),
        LocalIpcPeer(pid=os.getpid(), uid=own_uid(), same_user_enforced=False),
        LocalIpcPeer(pid=None, uid=None, same_user_enforced=True),
        LocalIpcPeer(pid=None, uid=None, same_user_enforced=True, pipe_client_pid=OPERATOR_PID),
    ],
    ids=["agent-session", "daemon-child", "pipe", "pipe-with-client"],
)
def test_every_same_user_peer_is_admitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, peer: LocalIpcPeer
) -> None:
    observed_handlers: list[tuple[str, str | None]] = []
    _install_seam_registry(
        monkeypatch, extra_callable=frozenset(), observed_preauth=[], observed_handlers=observed_handlers
    )
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        assert _send_via_wire(host, method, {}, peer=peer)["result"]["origin"] == "ipc"
        assert observed_handlers == [(method, "ipc")]
    finally:
        host.close()


def test_direct_invocations_with_none_origin_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed_preauth: list[tuple[str, str | None]] = []
    observed_handlers: list[tuple[str, str | None]] = []
    registry = _install_seam_registry(
        monkeypatch,
        extra_callable=frozenset({"daemon.proxy.get", "daemon.proxy.set"}),
        observed_preauth=observed_preauth,
        observed_handlers=observed_handlers,
    )
    host, _ = _open_seam_host(tmp_path, monkeypatch)
    try:
        with pytest.raises(DaemonRequestError) as direct_call:
            host.dispatcher.call("daemon.proxy.get", {})
        assert direct_call.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED

        with pytest.raises(DaemonRequestError) as direct_registry:
            registry.invoke(
                host.dispatcher._app,
                "daemon.proxy.set",
                {},
                trusted_message_origin=None,
            )
        assert direct_registry.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED

        no_peer_reply = json.loads(host._respond(_wire_request("daemon.proxy.get")).frame)
        assert no_peer_reply["error"]["code"] == ipc_errors.LOCAL_OPERATOR_REQUIRED

        onboarding = host.dispatcher.call(
            "onboarding.status",
            {},
            trusted_message_origin="ipc",
        )
        assert onboarding["origin"] is None
        assert observed_handlers == [("onboarding.status", None)]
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
    monkeypatch.setattr(DaemonProxy, "test", lambda *_a, **_kw: pytest.fail("probe must not run"))
    state = tmp_path / "state"
    app = DaemonApplication.from_environment(
        state_dir=state, socket_path=state / "daemon.sock",
        usage_factory=usage_factory, **daemon_dependencies(),
    )
    try:
        assert app.network_isolated is True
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

    def hook(method, app, origin):
        if method == "daemon.proxy.test":
            entered.set()
            assert release.wait(5)
        elif method == "daemon.proxy.get":
            read.set()

    _install_seam_registry(
        monkeypatch, extra_callable=frozenset(), observed_preauth=[],
        observed_handlers=[], handler_hook=hook,
    )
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
    assert all(row["result"]["origin"] == "ipc" for row in outcomes.values())
