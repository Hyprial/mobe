"""FastAPI/Uvicorn lifecycle, daemon dispatch and transport envelopes.

Decision (2026-12-18, #1287): the refresh lock serializes a live identity,
phase and readiness check before reuse. Only a verified handshake can install a
new view. Responses keep their admitting backend even across a later rebind.

Decision: daemon-first-z6c-one-step-rebind-20261117.  A ``local-gui`` listener
outlives the daemon's phase: the principal, the daemon handle and the bearer are
one immutable ``_Binding``.  Every request reads ``self._binding`` once and uses
only that object (principal, handle, authority to admit), so a request is wholly
of one principal.  ``rebind`` is the only writer of ``_binding`` after
construction and always holds ``_refresh_lock``; readers take no lock, and
assigning one reference is atomic, so a reader sees the whole old or the whole new
object.  The new bearer is accepted only inside the object that already holds the
new principal, and the old bearer is refused from the first assignment on.  The
swap is two assignments of two objects: the new binding is first installed
closed (``admit_after`` infinite), then replaced by an open copy with
``admit_after = monotonic()`` taken after the first assignment, still before the
capability file is written.  The closed object is load-bearing, though not
through its value alone: a request that read it is refused at once, and any
request that read it and then waited for ``_refresh_lock`` is refused by the
identity re-check, because the open copy replaced it before the lock is released.
Replacing the two assignments by one, stamped before the swap, lets a request
stamped in between authenticate with the old bearer and be admitted by the new
object.  A request the transport stamped (``started``, before it checks the
bearer) at or before the open stamp is refused ``DAEMON_UNAVAILABLE``, not
dispatched, because it may have been authenticated with the previous bearer.
Publish the bearer after the swap by atomic 0600 replacement of ``server.json``.
Publication failure closes admission and stops the server. The caller retires
the old handle before rebind. In-flight unary calls retain their principal,
streams recheck the binding before forwarding each frame. Refusal before the
swap leaves the previous binding installed. Never log the bearer.

Decision: embedded-request-http-listen-false-20261119 (2822, B1).  A server built
with ``listen=False`` is the same dispatch without a listener: ``start`` runs the
identity and catalog steps only (no runtime directory, no lock, no uvicorn, no
capability file, no ``server.json``), ``asgi_app`` hands the
one ASGI application to an in-process caller after ``start`` (it raises before),
and ``shutdown`` closes the binding so every admitted route of the cached
application refuses from then on; the unauthenticated ``/healthz`` and the schema
document still answer, so an embedder stops routing to it itself.  In listener
mode a hook that raises after the file was written leaves ``server.json`` naming
the closed bearer, which is refused.  ``rebind`` is the same in both modes:
the two assignments, then the publication, which is the capability file write
(a no-op without a listener) followed by ``on_rebound`` when one is given.  Both
sit in the one ``try`` whose failure closes the binding (``admit_after`` is
infinite), so a publication that fails, the hook raising included, leaves neither
bearer accepted and no half-installed binding.  The hook runs once per successful
rebind, with the open copy installed, never on a failed or refused rebind.  It
gets a ``Rebound`` (the new bearer, owner and actor), not
the private binding.  It runs on the rebinding thread while the refresh lock is
held: it must not block and must not call back into the server; it only hands the
value over (assign it, or ``call_soon_threadsafe``).  The default ``listen=True``
without a hook is the behaviour described above.

Decision: declared-call-deadline-20261210.  A route whose daemon catalog entry
declares ``timeoutSeconds`` gets ``min(timeoutSeconds, 120)`` as its request
budget instead of ``budgets.request_timeout``; undeclared routes keep the
configured default.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
import math
import os
import secrets
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, NamedTuple

from jsonschema import FormatChecker

from mobe import __version__
from mobe.kernel import (
    DaemonRequestError,
    RequestPortError,
    SchemaValidator,
    canonical_user_uri,
    daemon_request_declarations,
    daemon_request_once,
    ipc_errors,
    parse_user_uri,
)

from .catalog import (
    Backend,
    CALL_TIMEOUT_RANGE,
    CatalogProblem,
    ping_backend,
    CatalogView,
    HTTP_CONTRACT_VERSION,
    PHASE_REASONS,
    Route,
    build_view,
)
from .config import (
    RequestHttpConfig,
    RuntimeLock,
    prepare_runtime_dir,
    remove_server_json,
    write_server_json,
)
from .errors import HttpFailure, status_for

if TYPE_CHECKING:
    import uvicorn
    from .streams import StreamAdmission


class StartupRefusal(Exception):
    """A startup condition that must exit with a stable code."""

    def __init__(self, code: str, message: str, *, exit_code: int = 3, reason: str | None = None) -> None:
        self.code = code
        self.message = str(message)
        self.exit_code = exit_code
        self.reason = reason
        super().__init__(self.message)


@dataclass(frozen=True, slots=True)
class _Envelope:
    status: int
    payload: dict[str, Any]
    code: str | None = None
    dispatch: str | None = None
    backend: Backend | None = None
    resend: bool = False


class Rebound(NamedTuple):
    """What ``on_rebound`` receives: the principal binding a rebind just published."""

    token: str
    owner: str | None
    actor: str | None


@dataclass(frozen=True, slots=True)
class _Binding:
    config: RequestHttpConfig
    request_once: Callable[..., Any]
    token: str
    admit_after: float


def _check_binding(config: RequestHttpConfig, request_once: Any) -> None:
    if config.principal_kind == "local-gui":
        phase = getattr(request_once, "phase", None)
        if phase not in {"bootstrap", "serving"}:
            raise StartupRefusal("GUI_HOST_REQUIRED", "local-gui HTTP requires its admitted runtime host")
        if phase == "bootstrap":
            if config.owner is not None or config.actor is not None:
                raise StartupRefusal(
                    "PRINCIPAL_CONFIG_MISMATCH",
                    "a bootstrap GUI host has no owner and no actor",
                )
        elif config.owner is None or config.actor is None:
            raise StartupRefusal(
                "PRINCIPAL_CONFIG_MISMATCH",
                "a serving GUI host requires an owner and its canonical actor",
            )
    elif config.principal_kind != "local-operator":
        raise StartupRefusal("UNSUPPORTED_PRINCIPAL", "unsupported HTTP principal")


class RequestHttpServer:
    """Owns one listener, its capability file and the daemon catalog snapshot."""

    def __init__(
        self,
        config: RequestHttpConfig,
        *,
        request_once: Callable[..., Any] | None = None,
        listen: bool = True,
        on_rebound: Callable[[Rebound], None] | None = None,
    ) -> None:
        _check_binding(config, request_once)
        self._listen = listen
        self._on_rebound = on_rebound
        self._binding = _Binding(
            config,
            daemon_request_once if request_once is None else request_once,
            secrets.token_urlsafe(32),
            -math.inf,
        )
        self.lock = RuntimeLock(config.runtime_dir)
        self.semaphore = threading.BoundedSemaphore(config.budgets.max_concurrent)
        self._state_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._stop = threading.Event()
        self._view: CatalogView | None = None
        self._catalog_stale = False
        self._needs_rehandshake = False
        from .streams.watch import HostStream

        self._host_stream = HostStream(self)
        self._startup_declaration = ""
        self._startup_http = ""
        self._uvicorn: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._app: Any | None = None
        self._started = False

    @property
    def config(self) -> RequestHttpConfig:
        return self._binding.config

    @property
    def request_once(self) -> Callable[..., Any]:
        return self._binding.request_once

    @property
    def token(self) -> str:
        return self._binding.token

    # -- startup ---------------------------------------------------------

    def asgi_app(self) -> Any:
        """Return the one ASGI application of a started server.

        Raises ``RuntimeError`` before ``start`` has built it.
        """
        if self._app is None:
            raise RuntimeError("the ASGI application exists only after start")
        return self._app

    def _handshake(self) -> None:
        view = self._fetch(self.request_once)
        self._verify_identity(view, self.config)
        self._view = view
        self._startup_declaration = view.declaration_digest
        self._startup_http = view.http_contract_digest
        for name, reason in sorted(view.skipped.items()):
            self._log("unsupported_method", method=name, reason=reason)
        from .app import build_app

        self._app = build_app(self)
        with self._refresh_lock:
            self._host_stream.restart(self._binding)

    def start(self) -> None:
        if not self._listen:
            self._handshake()
            self._started = True
            self._log("started", pid=os.getpid(), endpoint=None, methods=sorted(self._view.routes), digest=self._startup_http)
            return
        prepare_runtime_dir(self.config)
        self.lock.acquire()
        try:
            self._handshake()
            self._start_uvicorn()
            self._write_capability_file()
            self._started = True
            self._log(
                "started",
                pid=os.getpid(),
                endpoint=self.endpoint,
                methods=sorted(self._view.routes),
                digest=self._startup_http,
            )
        except BaseException:
            with self._refresh_lock:
                self._host_stream.restart(None)
            self._stop_uvicorn()
            self._close_runtime()
            raise

    def _start_uvicorn(self) -> None:
        import uvicorn

        from .app import http_protocol_class

        config = uvicorn.Config(
            self._app,
            host=self.config.host,
            port=self.config.port,
            log_level="warning",
            log_config=None,
            access_log=False,
            lifespan="on",
            loop="asyncio",
            http=http_protocol_class(self.config.budgets.header_timeout),
            proxy_headers=False,
            server_header=False,
            timeout_graceful_shutdown=self.config.budgets.shutdown_drain,
            timeout_keep_alive=int(self.config.budgets.idle_timeout),
        )
        server = uvicorn.Server(config)
        self._uvicorn = server
        self._thread = threading.Thread(
            target=server.run, name="request-http-uvicorn", daemon=True
        )
        self._thread.start()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if server.started:
                return
            if not self._thread.is_alive():
                break
            time.sleep(0.01)
        server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=self.config.budgets.shutdown_drain + 5.0)
            if self._thread.is_alive():
                server.force_exit = True
                self._thread.join(timeout=5.0)
        self._uvicorn = None
        self._thread = None
        raise StartupRefusal(
            "BIND_FAILED",
            f"uvicorn failed to listen on {self.config.host}:{self.config.port}",
            exit_code=4,
        )

    def _verify_identity(self, view: CatalogView, config: RequestHttpConfig) -> None:
        backend = view.backend
        if backend.version != __version__ or view.package_version != __version__:
            raise StartupRefusal(
                ipc_errors.VERSION_MISMATCH,
                f"daemon version {backend.version!r} differs from package {__version__!r}",
            )
        if config.principal_kind == "local-gui" and (backend.phase == "bootstrap") != (config.owner is None):
            raise StartupRefusal("PRINCIPAL_CONFIG_MISMATCH", "GUI phase changed")
        if backend.owner != config.owner:
            raise StartupRefusal("PRINCIPAL_CONFIG_MISMATCH", "configured principal.owner differs from the daemon owner")
        expected = canonical_user_uri(backend.owner) if backend.owner is not None else None
        if config.actor != expected:
            raise StartupRefusal("PRINCIPAL_CONFIG_MISMATCH", "configured principal.actor is not the daemon owner's user identity")

    def _write_capability_file(self) -> None:
        if not self._listen:
            return
        assert self._view is not None
        assert self._uvicorn is not None
        binding = self._binding
        config = binding.config
        document = {
            "schemaVersion": 1,
            "pid": self._pid(),
            "endpoint": self.endpoint,
            "token": binding.token,
            "httpContractVersion": HTTP_CONTRACT_VERSION,
            "catalogDigest": self._startup_http,
            "declarationDigest": self._startup_declaration,
            "packageVersion": __version__,
            "backend": self._view.backend.as_json(),
            "principal": {
                "kind": config.principal_kind,
                "owner": config.owner,
                "actor": config.actor,
            },
            "startedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        try:
            write_server_json(config.runtime_dir, document)
        except OSError as error:
            raise StartupRefusal(
                "RUNTIME_UNAVAILABLE", f"cannot write server.json: {error.strerror}", exit_code=4
            ) from error

    def _pid(self) -> int:
        return os.getpid()

    @property
    def endpoint(self) -> str:
        assert self._uvicorn is not None
        servers = self._uvicorn.servers
        if not servers or not servers[0].sockets:
            raise RuntimeError("uvicorn has not published its listening socket")
        host, port = servers[0].sockets[0].getsockname()[:2]
        return f"http://{host}:{port}"

    def _stop_uvicorn(self) -> None:
        server = self._uvicorn
        self._uvicorn = None
        if server is None:
            return
        server.should_exit = True
        thread = self._thread
        self._thread = None
        if thread is None:
            return
        thread.join(timeout=self.config.budgets.shutdown_drain + 5.0)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=5.0)
        if thread.is_alive():
            self._uvicorn, self._thread = server, thread
            raise StartupRefusal("GUI_HTTP_DRAIN_FAILED", "request listener did not drain")

    def shutdown(self, *, remove_capability: bool = True) -> None:
        if not self._started or self._stop.is_set():
            return
        self._stop.set()
        with self._refresh_lock:
            self._host_stream.restart(None)
            if not self._listen:
                self._binding = replace(self._binding, admit_after=math.inf)
        self._stop_uvicorn()
        self._close_runtime(remove_capability=remove_capability)
        self._started = False
        self._log("stopped")

    def _close_runtime(self, *, remove_capability: bool = True) -> None:
        if not self._listen:
            return
        try:
            if remove_capability:
                remove_server_json(self.config.runtime_dir)
        finally:
            self.lock.release()

    # -- catalog / handshake --------------------------------------------

    def _probe(self, request_once: Callable[..., Any], timeout: float) -> dict[str, Any]:
        return request_once("ping", {"catalogReadiness": True}, socket_path=self.config.socket_path, timeout=timeout)

    def observe_catalog(self, epoch: str, phase: str, *, binding: _Binding) -> bool:
        """A stream mismatch marks the view stale and asks the caller to reconnect. Only a live probe can install a view."""
        with self._state_lock:
            view = self._view
            stale = (binding is self._binding and view is not None
                     and (epoch, phase) != (view.backend.epoch, view.backend.phase))
            self._needs_rehandshake = self._needs_rehandshake or stale
            return stale

    def _fetch(self, request_once: Callable[..., Any]) -> CatalogView:
        local_entries = daemon_request_declarations()
        for attempt in range(3):
            try:
                timeout = 5.0 - attempt
                socket = self.config.socket_path
                ping = self._probe(request_once, timeout)
                before = ping_backend(ping, str(socket))
                catalog = request_once("daemon.catalog", {}, socket_path=socket, timeout=timeout)
                if not isinstance(catalog, dict) or before.epoch != catalog.get("epoch"):
                    continue
                if before != ping_backend(self._probe(request_once, timeout), str(socket)):
                    continue
                return build_view(ping, catalog, socket_path=str(socket), local_entries=local_entries)
            except (RequestPortError, DaemonRequestError, OSError, TimeoutError) as error:
                raise StartupRefusal("BACKEND_UNAVAILABLE", "the daemon is not reachable", exit_code=3) from error
            except CatalogProblem as problem:
                raise StartupRefusal("CATALOG_MISMATCH", problem.message, reason=problem.reason) from problem
        raise StartupRefusal(
            "CATALOG_MISMATCH",
            "daemon ping and catalog snapshots do not share one epoch and readiness state",
            reason="EPOCH_INCONSISTENT",
        )

    def _apply_view(self, view: CatalogView) -> None:
        with self._state_lock:
            if (
                view.declaration_digest != self._startup_declaration
                or view.http_contract_digest != self._startup_http
            ):
                self._catalog_stale = True
                raise HttpFailure(
                    "CATALOG_STALE",
                    "the daemon's HTTP contract differs from the one this entry published; reopen the GUI if this persists",
                    dispatch="not-dispatched",
                )
            previous = self._view
            if previous is not None and (
                view.backend.version != previous.backend.version
                or view.package_version != previous.package_version
                or view.backend.node_id != previous.backend.node_id
                or view.backend.owner != previous.backend.owner
            ):
                self._catalog_stale = True
                raise HttpFailure("CATALOG_MISMATCH", "daemon identity or version changed", dispatch="not-dispatched")
            if self._app is not None:
                self._app.openapi_schema = None
            self._view = view
            self._catalog_stale = False
            self._needs_rehandshake = False
            if previous is not None and view.backend.epoch != previous.backend.epoch:
                try:
                    self._write_capability_file()
                except StartupRefusal:
                    self._catalog_stale = True

    def refresh(self, *, force: bool, binding: _Binding | None = None) -> tuple[CatalogView, str]:
        """Recheck the binding before reuse. A legacy serving ping requires a full lookup.

        A healthy host stream that proved the current view stands in for the probe (#1545).
        """
        probe_seen = self._host_stream.probes.started
        with self._refresh_lock:
            if binding is not None:
                self._still(binding)
            current = self._view
            stream = self._host_stream
            session = stream.session()
            stream.local.skipped = False
            try:
                if (current is not None and not (force or self._needs_rehandshake or self._catalog_stale)
                        and (current.backend.readiness is not None or current.backend.phase == "bootstrap")):
                    if stream.proves(current):
                        stream.local.skipped = True
                        return current, current.backend.phase
                    if (probe := stream.probes.serves(probe_seen, self._binding, current, session)) is not None:
                        stream.local.skipped = True
                        return current, probe.phase
                    stream.probes.begin()
                    probe = ping_backend(self._probe(self.request_once, 5), str(self.config.socket_path))
                    if probe == current.backend:
                        stream.probes.keep(self._binding, current, session, probe)
                        stream.prove(session, current)
                        return current, probe.phase
                stream.probes.discard()
                view = self._fetch(self.request_once)
            except (RequestPortError, DaemonRequestError, OSError, TimeoutError) as error:
                raise HttpFailure(ipc_errors.DAEMON_UNAVAILABLE, "the daemon is not reachable", dispatch="not-dispatched") from error
            except CatalogProblem as problem:
                raise HttpFailure("CATALOG_STALE", problem.message, dispatch="not-dispatched") from problem
            except StartupRefusal as refusal:
                if refusal.code == "BACKEND_UNAVAILABLE":
                    raise HttpFailure(ipc_errors.DAEMON_UNAVAILABLE, "the daemon is not reachable", dispatch="not-dispatched") from refusal
                raise HttpFailure(
                    "CATALOG_STALE", refusal.message, dispatch="not-dispatched", data={"reason": refusal.reason}
                ) from refusal
            self._apply_view(view)
            stream.prove(session, view)
            return view, view.backend.phase

    def principal_watch(self) -> str | None:
        """``healthy`` while the host stream lives, ``ended`` once after it ends, else ``None``."""
        return self._host_stream.watch()

    def current_view(self) -> CatalogView:
        assert self._view is not None
        return self._view

    def rebind(self, config: RequestHttpConfig, *, request_once: Callable[..., Any]) -> None:
        """Install another principal behind the same listener, with a new bearer.

        The caller has already closed the previous daemon handle.  Everything
        that can refuse runs against the new handle before anything is
        installed; the install is one assignment of one ``_Binding``.
        """

        with self._refresh_lock:
            if not self._listen and self._stop.is_set():
                raise RuntimeError("the stopped server cannot be rebound")
            current = self._binding.config
            if current.principal_kind != "local-gui" or any(
                getattr(config, field) != getattr(current, field)
                for field in ("host", "runtime_dir", "socket_path", "principal_kind")
            ):
                raise StartupRefusal(
                    "PRINCIPAL_CONFIG_MISMATCH",
                    "a rebind keeps the listener, runtime directory, socket and principal kind",
                )
            _check_binding(config, request_once)
            view = self._fetch(request_once)
            self._verify_identity(view, config)
            if (
                view.declaration_digest != self._startup_declaration
                or view.http_contract_digest != self._startup_http
            ):
                raise StartupRefusal(
                    "CATALOG_MISMATCH",
                    "the daemon contract differs from the published one",
                    reason="CONTRACT_CHANGED",
                )
            closed = _Binding(config, request_once, secrets.token_urlsafe(32), math.inf)
            with self._state_lock:
                self._binding = closed
                self._view = view
                self._catalog_stale = False
                self._needs_rehandshake = False
                if self._app is not None:
                    self._app.openapi_schema = None
            self._binding = replace(closed, admit_after=time.monotonic())
            self._host_stream.restart(self._binding)
            try:
                self._write_capability_file()
                if self._on_rebound is not None:
                    self._on_rebound(Rebound(self._binding.token, config.owner, config.actor))
            except BaseException:
                self._binding = replace(self._binding, admit_after=math.inf)
                raise
            self._log("rebound", phase=view.backend.phase)

    # -- request handling ------------------------------------------------

    def _error_payload(self, failure: HttpFailure, request_id: str, method: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schemaVersion": 1,
            "ok": False,
            "requestId": request_id,
            "code": failure.code,
            "message": failure.message,
            "dispatch": failure.dispatch,
        }
        if method is not None:
            payload["method"] = method
        if failure.data is not None:
            payload["data"] = failure.data
        return payload

    def _admit(self, started: float) -> _Binding:
        binding = self._binding
        if started <= binding.admit_after:
            raise _superseded()
        return binding

    def _still(self, binding: _Binding) -> None:
        if self._binding is not binding:
            raise _superseded()

    def _ready(self, request_id: str, started: float) -> _Envelope:
        try:
            binding = self._admit(started)
            view, phase = self.refresh(force=False, binding=binding)
            self._still(binding)
        except HttpFailure as failure:
            payload = {
                "schemaVersion": 1,
                "ok": False,
                "ready": False,
                "transport": "ready",
                "code": failure.code,
                "reason": failure.data.get("reason") if isinstance(failure.data, dict) else None,
                "requestId": request_id,
            }
            return _Envelope(failure.status, payload, failure.code, failure.dispatch)
        not_ready = sorted(
            name
            for name, route in view.routes.items()
            if route.state != "available" and route.reason not in PHASE_REASONS
        )
        ready = (phase in {"serving", "reconciled"} or (phase == "bootstrap" and binding.config.principal_kind == "local-gui")) and not not_ready
        payload = {
            "ok": ready,
            "ready": ready,
            "transport": "ready",
            "backend": {
                "available": True,
                "version": view.backend.version,
                "nodeId": view.backend.node_id,
                "owner": view.backend.owner,
                "epoch": view.backend.epoch,
            },
            "catalog": {
                "fresh": True,
                "catalogDigest": view.http_contract_digest,
                "declarationDigest": view.declaration_digest,
            },
            "methods": [
                {"name": route.name, "state": route.state}
                for route in sorted(view.routes.values(), key=lambda item: item.name)
            ],
            "notReady": not_ready,
        }
        if not ready and phase not in {"serving", "reconciled"}:
            payload["reason"] = "RESTORE_IN_PROGRESS"
            payload["code"] = ipc_errors.DAEMON_RESTORING
        elif not_ready:
            payload["code"] = "HTTP_NOT_READY"
        return _Envelope(200 if ready else 503, payload, backend=view.backend)

    def _catalog(self, request_id: str, started: float) -> _Envelope:
        try:
            binding = self._admit(started)
            view, _phase = self.refresh(force=False, binding=binding)
            self._still(binding)
        except HttpFailure as failure:
            return _Envelope(failure.status, self._error_payload(failure, request_id), failure.code, failure.dispatch)
        payload = {
            "schemaVersion": 1,
            "ok": True,
            "httpContractVersion": HTTP_CONTRACT_VERSION,
            "catalogVersion": view.catalog_version,
            "catalogDigest": view.http_contract_digest,
            "declarationDigest": view.declaration_digest,
            "generatedFrom": "daemon.catalog",
            "backend": {
                "kind": view.backend.kind,
                "version": view.backend.version,
                "nodeId": view.backend.node_id,
                "owner": view.backend.owner,
                "epoch": view.backend.epoch,
            },
            "principal": {
                "kind": binding.config.principal_kind,
                "owner": binding.config.owner,
                "actor": binding.config.actor,
            },
            "methods": [
                route.public_json()
                for route in sorted(view.routes.values(), key=lambda item: item.name)
            ],
        }
        return _Envelope(200, payload, backend=view.backend)

    def _invoke(
        self,
        name: str,
        request_id: str,
        started: float,
        params: dict[str, Any],
        expected_digest: str | None,
        stream: bool = False,
    ) -> _Envelope | StreamAdmission:
        """Resend once after a forced refresh only what provably never left (#1545)."""
        original = dict(params)
        retry = True
        while True:
            try:
                admitted = self._admit(started)
                view, _phase = self.refresh(force=not retry, binding=admitted)
                self._host_stream.require_owner(admitted, view.routes.get(name))
                self._still(admitted)
            except HttpFailure as failure:
                return _Envelope(failure.status, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)
            result = self._dispatch(admitted, view, name, request_id, started, params, expected_digest, stream)
            if not (retry and isinstance(result, _Envelope) and result.resend):
                return replace(result, backend=view.backend) if isinstance(result, _Envelope) else result
            retry, params = False, dict(original)

    def _dispatch(
        self, admitted: _Binding, view: CatalogView, name: str, request_id: str, started: float,
        params: dict[str, Any], expected_digest: str | None, stream: bool,
    ) -> _Envelope | StreamAdmission:
        if expected_digest is not None and expected_digest != view.http_contract_digest:
            failure = HttpFailure(
                "CATALOG_MISMATCH",
                "request catalog digest differs from the served contract",
                status=409,
            )
            return _Envelope(409, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)
        route = view.routes.get(name)
        if route is None:
            failure = HttpFailure(ipc_errors.METHOD_NOT_FOUND, "unknown or unexposed method", status=404)
            return _Envelope(404, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)
        if route.state != "available" or not route.callable:
            failure = HttpFailure(
                "HTTP_NOT_READY",
                _NOT_READY_MESSAGES.get(route.reason or "", "method is not ready"),
                data={"reason": route.reason or "HTTP_NOT_READY"},
            )
            return _Envelope(503, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)

        if route.mode == "server-stream" and (not stream or not expected_digest):
            failure = HttpFailure(ipc_errors.INVALID_ARGUMENT, "stream requires Accept and catalog pin", status=400)
            return _Envelope(400, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)
        forbidden = sorted(field for field in route.http_forbidden if field in params)
        if forbidden:
            failure = HttpFailure(
                ipc_errors.INVALID_ARGUMENT,
                "daemon session identity is not accepted over HTTP: "
                + ", ".join(forbidden),
                status=400,
            )
            return _Envelope(400, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)

        binding = route.http_binding["identity"]
        mode = binding["mode"]
        param: str | None = None
        selector_forbidden = False
        selector_in_body = False
        expected_selector: str | None = None
        if route.mode == "server-stream" and admitted.config.owner is None:
            if params:
                raise HttpFailure(ipc_errors.SENDER_NOT_AUTHENTICATED, "bootstrap only admits catalog", status=403)
        elif mode in {"local-owner-selector", "local-owner-user-selector"}:
            expected_selector = canonical_user_uri(admitted.config.owner)
        if expected_selector is not None:
            param = str(binding["param"])
            selector_forbidden = param in route.http_forbidden
            selector_in_body = param in params
            if not selector_forbidden and param not in params:
                params[param] = expected_selector
        error = _first_schema_error(route.params_schema, params)
        if error is not None:
            path = "/".join(str(part) for part in error.absolute_path) or "<root>"
            failure = HttpFailure(
                ipc_errors.INVALID_ARGUMENT,
                f"{name} params do not match the declared schema at {path}",
                status=400,
            )
            return _Envelope(400, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)
        # Host-only fields are injected after the body schema check so the
        # HTTP projection can omit them from properties/required entirely.
        if selector_forbidden and param is not None:
            params[param] = expected_selector
        on_behalf_of = route.http_binding.get("onBehalfOf")
        if isinstance(on_behalf_of, str) and on_behalf_of:
            params[on_behalf_of] = admitted.config.actor
        if param is not None:
            provided = params.get(param)
            if (
                provided != expected_selector
                or (
                    selector_in_body
                    and mode in {"local-owner-selector", "local-owner-user-selector"}
                )
            ):
                failure = HttpFailure(
                    "PRINCIPAL_MISMATCH",
                    "selector does not match the configured local operator",
                    status=403,
                    data={"field": param},
                )
                return _Envelope(403, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)

        request_budget = admitted.config.budgets.request_timeout
        if route.timeout_seconds is not None:
            request_budget = min(route.timeout_seconds, CALL_TIMEOUT_RANGE[1])
        timeout = request_budget - (time.monotonic() - started)
        if timeout > 0 and name == "message.send" and parse_user_uri(params["to"][0]) is not None:
            target = params["to"][0]
            verified = _remote_user_target(admitted, view.routes.get("targets"), target, timeout)
            try:
                self._still(admitted)
                if not verified:
                    raise HttpFailure(ipc_errors.TARGET_UNRESOLVED, "no verified remote user target")
            except HttpFailure as failure:
                return _Envelope(failure.status, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)
            timeout = request_budget - (time.monotonic() - started)
        if timeout <= 0:
            failure = HttpFailure(
                "HTTP_TIMEOUT",
                "request budget expired before dispatch",
                status=408,
            )
            return _Envelope(408, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)
        if route.mode == "server-stream":
            from .streams import StreamAdmission
            return StreamAdmission(admitted, route, request_id, params, started + min(15, request_budget), view.http_contract_digest)
        try:
            result = admitted.request_once(
                name, params, socket_path=admitted.config.socket_path, timeout=timeout
            )
        except Exception as error:  # classified below; never logs params
            return self._daemon_failure(error, route, request_id, name)
        invalid = False
        if route.result_filter is not None:
            invalid = _first_schema_error(route.ipc_result_schema, result) is not None
            if not invalid:
                result = route.result_filter(result)
        if invalid or _first_schema_error(route.result_schema, result) is not None:
            failure = HttpFailure(
                "INVALID_RESPONSE",
                "daemon returned a result outside the declared schema",
                status=502,
                dispatch="unknown",
            )
            return _Envelope(502, self._error_payload(failure, request_id, name), failure.code, failure.dispatch)
        payload = {
            "schemaVersion": 1,
            "ok": True,
            "method": name,
            "requestId": request_id,
            "dispatch": "dispatched",
            "result": result,
        }
        self._log("request", requestId=request_id, method=name, outcome="ok", dispatch="dispatched")
        return _Envelope(200, payload)

    def _daemon_failure(self, error: Exception, route: Route, request_id: str, name: str) -> _Envelope:
        code: str
        dispatch = "unknown"
        data: Any = None
        if isinstance(error, ipc_errors.DaemonUnavailableError):
            code, dispatch = ipc_errors.DAEMON_UNAVAILABLE, "not-dispatched"
        elif isinstance(error, ipc_errors.DaemonRestoringError):
            code, dispatch = ipc_errors.DAEMON_RESTORING, "not-dispatched"
        elif isinstance(error, ipc_errors.DaemonDisconnectedError):
            code = ipc_errors.DAEMON_DISCONNECTED
        elif isinstance(error, ipc_errors.IpcTimeoutError):
            code = ipc_errors.IPC_TIMEOUT
            if error.before_send:
                dispatch = "not-dispatched"
        elif isinstance(error, (RequestPortError, DaemonRequestError)):
            raw = getattr(error, "code", ipc_errors.DAEMON_ERROR)
            data = getattr(error, "data", None)
            if raw == "ACCOUNT_REQUIRED":
                code, dispatch = "HTTP_NOT_READY", "not-dispatched"
                data = {"reason": raw}
                self._needs_rehandshake = True
            elif raw in {"INVALID_JSON", "INVALID_RESPONSE", "IPC_RESPONSE_TOO_LARGE"}:
                code = "INVALID_RESPONSE"
            elif raw == ipc_errors.VERSION_MISMATCH:
                code = ipc_errors.VERSION_MISMATCH
            elif any(item.get("code") == raw for item in route.errors):
                code, dispatch = raw, "dispatched"
            else:
                code = ipc_errors.DAEMON_ERROR
        else:
            code = ipc_errors.DAEMON_ERROR
        if dispatch == "unknown":
            self._needs_rehandshake = True
        status = status_for(code)
        failure = HttpFailure(code, _safe_daemon_message(code), status=status, dispatch=dispatch)
        if code == "HTTP_NOT_READY":
            failure.data = data
        elif dispatch == "dispatched" and data is not None:
            failure.data = _declared_error_data(route, code, data)
        self._log(
            "request",
            requestId=request_id,
            method=name,
            outcome=code,
            dispatch=dispatch,
        )
        resend = isinstance(error, ipc_errors.DaemonRestoringError) or (
            isinstance(error, ipc_errors.DaemonUnavailableError) and error.before_send)
        return _Envelope(status, self._error_payload(failure, request_id, name), failure.code, failure.dispatch, resend=resend)

    def _log(self, event: str, **fields: Any) -> None:
        record = {"event": event, **fields}
        print(json.dumps(record, separators=(",", ":"), sort_keys=True), file=sys.stderr, flush=True)


_NOT_READY_MESSAGES = {
    "ACCOUNT_REQUIRED": "no account on this home yet; sign in first",
    "BOOTSTRAP_ONLY": "this method is only available before an account is initialized",
}


def _remote_user_target(admitted: _Binding, route: Route | None, target: str, timeout: float) -> bool:
    if route is None or route.state != "available" or not route.callable:
        return False
    try:
        result = admitted.request_once(
            "targets", {"kind": "user"}, socket_path=admitted.config.socket_path, timeout=timeout
        )
    except Exception:
        return False
    if _first_schema_error(route.result_schema, result) is not None:
        return False
    matches = [row for row in result["targets"] if target in (row["targetUri"], row["actor"])]
    if len(matches) != 1:
        return False
    row = matches[0]
    orgs = row.get("orgs")
    return (
        row["targetKind"] == "user" and row["targetUri"] == row["actor"] == target
        and row["status"] == "unknown" and row["deliverable"] is True
        and bool(orgs) and all(org.strip() for org in orgs)
    )


def _superseded() -> HttpFailure:
    return HttpFailure(
        ipc_errors.DAEMON_UNAVAILABLE,
        "the principal of this entry changed; retry with the published bearer",
        dispatch="not-dispatched",
    )


def _first_schema_error(schema: Any, value: Any) -> Any | None:
    validator = SchemaValidator(_plain(schema), format_checker=FormatChecker())
    error = next(iter(sorted(validator.iter_errors(value), key=lambda item: tuple(str(part) for part in item.absolute_path))), None)
    return error


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _safe_daemon_message(code: str) -> str:
    if code == "HTTP_NOT_READY":
        return _NOT_READY_MESSAGES["ACCOUNT_REQUIRED"]
    if code == ipc_errors.ORG_ACTOR_TIMEOUT:
        return "the organization actor did not respond in time; the operation outcome is unknown"
    if code in {
        ipc_errors.DAEMON_ERROR,
        "INVALID_RESPONSE",
        ipc_errors.IPC_TIMEOUT,
        ipc_errors.DAEMON_DISCONNECTED,
        ipc_errors.DAEMON_UNAVAILABLE,
    }:
        return "the daemon did not return a usable result"
    return "the daemon refused the request"


def _declared_error_data(route: Route, code: str, data: Any) -> Any | None:
    declared = next((item for item in route.errors if item.get("code") == code), None)
    if declared is None or not isinstance(data, dict):
        return None
    schema = declared.get("dataSchema")
    if not isinstance(schema, dict):
        return None
    return data if _first_schema_error(schema, data) is None else None


__all__ = ["Rebound", "RequestHttpServer", "StartupRefusal"]
