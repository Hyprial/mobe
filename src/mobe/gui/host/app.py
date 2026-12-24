# The browser principal comes from the session phase and launcher authority.
# Authority and session checks fence the upstream relay. A host failure after
# a write was sent carries dispatch unknown. The admission middleware catches
# request exceptions inside Starlette's ServerErrorMiddleware so the ASGI
# server cannot log a traceback containing request or upstream data.
# /docs uses the SPA fallback without the docs capability in static mode.
# Live mode reserves /docs and gated tool paths before contacting Vite.
# The docs page opens its own session with the same view credential. The schema
# route authenticates that session and projects the daemon driver's schema.
"""FastAPI entry for the same-origin session host."""

from __future__ import annotations

import json
import logging
import re
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from typing import Any, Callable, Mapping, Protocol
from urllib.parse import unquote

import httpx
from fastapi import FastAPI, Request, Response, WebSocket
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.routing import request_response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mobe.kernel import ipc_errors

from .config import DECLARED_DEADLINE_MARGIN_SECONDS, AuthorityUnavailable, AuthorityView, HostConfig
from .envelope import (
    MAX_REQUEST_BYTES,
    MAX_SESSION_BYTES,
    HostFailure,
    failure_reply,
    json_object,
    json_reply,
    new_request_id,
    raw_query,
    raw_target_path,
    relay_reply,
    single_header,
    success_reply,
)
from .session import (
    Clock,
    GuiSession,
    SessionAuthority,
    SessionStore,
    SystemClock,
    log_session_refusal,
    random_token,
    require_same_origin,
)
from .upstream import UpstreamClient
from .streams import StreamReply
from .web.devtools import DOCS_ASSETS_PREFIX, DOCS_PATH, SCHEMA_PATH, DevTools, is_tool_path
from .web.launch import LaunchFiles
from .web.live import CLOSE_INTERNAL, CLOSE_POLICY, LiveUpstream, close_websocket

REQUEST_PREFIX = "/daemon/request"
METHOD_NAME = re.compile(r"^[a-z][A-Za-z0-9]*(?:[._-][A-Za-z0-9]+)*$")
SESSION_PATH = "/daemon/session"
HEALTH_PATH = "/__gui/healthz"
SESSION_CONTRACT = {"version": 2, "min": 2, "max": 2}
SESSION_CONTRACT_HEADER = "x-mobe-session-contract"
LOG = logging.getLogger(__name__)


class Resources(Protocol):
    """Serves static assets and reports their state to the launcher probe."""

    def health(self) -> Mapping[str, Any]: ...

    def serve(self, path: str, *, head: bool) -> Response: ...


def _method_label(path: str) -> str | None:
    prefix = f"{REQUEST_PREFIX}/"
    return (path[len(prefix):] or None) if path.startswith(prefix) else None


def _daemon_missing(path: str) -> HostFailure:
    return HostFailure(404, ipc_errors.METHOD_NOT_FOUND, "unknown daemon request path", method=_method_label(path))


def _internal_failure() -> HostFailure:
    return HostFailure(500, "HOST_INTERNAL_ERROR", "the same-origin host could not complete the request")


def _request_failure(scope: Scope, failure: HostFailure, headers: Mapping[str, str] | None = None) -> Response:
    state = scope["state"]
    if state["write_may_have_been_sent"]:
        failure = failure.but(dispatch="unknown")
    return failure_reply(state["request_id"], failure, headers)


def _opens_the_page(scope: Scope, raw_path: str, headers: Headers) -> bool:
    """A window going to the entry page, the one step a local launch page takes."""
    return (
        scope["method"] == "GET"
        and raw_path == "/"
        and headers.getlist("sec-fetch-mode") == ["navigate"]
        and headers.getlist("sec-fetch-dest") == ["document"]
    )


class _Admission:
    """Gate each HTTP request or WebSocket upgrade without consuming its body."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        websocket = scope["type"] == "websocket"
        scope.setdefault("state", {}).update(request_id=new_request_id(), write_may_have_been_sent=False)
        raw_path = raw_target_path(scope)
        decoded = unquote(raw_path)
        classified = f"/{decoded.lstrip('/')}"
        daemon_path = classified.startswith("/daemon/")
        started = False
        closed = False

        async def track(message: Message) -> None:
            nonlocal started, closed
            started |= message["type"] in ("http.response.start", "websocket.accept")
            closed |= message["type"] == "websocket.close"
            if scope.get("method") == "HEAD" and message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        try:
            headers = Headers(scope=scope)
            server = scope.get("server")
            origin = headers.getlist("origin")
            fetch_site = headers.getlist("sec-fetch-site")
            if fetch_site == ["cross-site"] and not websocket and _opens_the_page(scope, raw_path, headers):
                fetch_site = []
            require_same_origin(
                host=single_header(headers, "host"),
                origin=", ".join(origin) if origin else None,
                fetch_site=", ".join(fetch_site) if fetch_site else None,
                listener_port=server[1] if server else None,
                require_origin=websocket or (daemon_path and scope["method"] != "GET"),
            )
            if "\\" in decoded or any(segment in (".", "..") for segment in decoded.split("/")):
                raise HostFailure(404, "NOT_FOUND", "not found")
            if daemon_path and (websocket or raw_path != classified):
                raise _daemon_missing(raw_path)
            if classified.startswith(DOCS_ASSETS_PREFIX) and (websocket or raw_path != classified):
                raise HostFailure(404, "NOT_FOUND", "not found")
            if websocket and not raw_path.startswith("/"):
                raise HostFailure(400, ipc_errors.INVALID_REQUEST, "request target is not a valid origin-form URL")
            await self.app({**scope, "path": raw_path}, receive, track)
        except HostFailure as failure:
            if websocket:
                if not closed:
                    await close_websocket(WebSocket(scope, receive, send), CLOSE_POLICY)
            elif not started:
                if failure.status != 404 and failure.method is None:
                    failure = failure.but(method=_method_label(raw_path))
                await _request_failure(scope, failure)(scope, receive, track)
        except Exception:
            with suppress(Exception):
                LOG.error("GUI host request failed")
            if websocket and not closed:
                await close_websocket(WebSocket(scope, receive, send), CLOSE_INTERNAL)
            elif not started and not websocket:
                failure = _internal_failure().but(method=_method_label(raw_path))
                await _request_failure(scope, failure)(scope, receive, track)


def principal_view(config: HostConfig, session: GuiSession) -> dict[str, Any]:
    """Explicit nulls for bootstrap, the verified identity for a serving view."""
    principal = config.principal
    if session.phase == "bootstrap" or principal is None:
        return {"kind": "anonymous-bootstrap", "owner": None, "node": None, "actor": None}
    return {"kind": "serving", "owner": principal.owner, "node": principal.node, "actor": principal.actor}


def _grant_invalid() -> HostFailure:
    return HostFailure(403, "LAUNCH_GRANT_INVALID", "The launch link is invalid or has expired. Please reopen it.")


def _require_contract_version(request: Request) -> None:
    if single_header(request.headers, SESSION_CONTRACT_HEADER) == str(SESSION_CONTRACT["version"]):
        return
    raise HostFailure(
        409,
        "SESSION_CONTRACT_UNSUPPORTED",
        "The page and service are from different versions. Please update both to the same commit.",
        data={"min": SESSION_CONTRACT["min"], "max": SESSION_CONTRACT["max"]},
    )


class HostApp:
    """State and endpoints of one GUI session host."""

    def __init__(
        self,
        config: HostConfig,
        assets: Resources | None,
        *,
        upstream: UpstreamClient,
        clock: Clock,
        tokens: Callable[[], str],
        on_grant_consumed: Callable[[], None] | None,
        live: LiveUpstream | None = None,
        dev_tools: DevTools | None = None,
        authority: Callable[[], HostConfig] | None = None,
    ) -> None:
        self.config = config
        self.assets = assets
        self.live = live
        self.dev_tools = dev_tools
        self.upstream = upstream
        self.streams: dict[str, StreamReply] = {}
        self.clock = clock
        self.store = SessionStore(config, clock=clock, tokens=tokens)
        self.authority = AuthorityView(config, self.store.invalidate_business_sessions, authority)
        self.launch = LaunchFiles(config, self.store, clock)
        self._on_grant_consumed = on_grant_consumed

    @asynccontextmanager
    async def lifespan(self, _app: FastAPI):
        async with AsyncExitStack() as cleanup:
            if self.live is not None:
                cleanup.push_async_callback(self.live.aclose)
            cleanup.push_async_callback(self.upstream.aclose)
            cleanup.callback(self.launch.close)
            self.launch.start()
            yield

    async def _websocket(self, socket: WebSocket) -> None:
        path = raw_target_path(socket.scope)
        if self.live is None or self._live_resource_denied(path):
            await close_websocket(socket, CLOSE_POLICY)
            return
        await self.live.relay_websocket(socket, path)

    async def _resource(self, request: Request) -> Response:
        path = raw_target_path(request.scope)
        if path.startswith("/daemon/"):
            raise HTTPException(404)
        if request.method not in ("GET", "HEAD"):
            raise HTTPException(405, headers={"Allow": "GET, HEAD"})
        if path.startswith(DOCS_ASSETS_PREFIX):
            name = path[len(DOCS_ASSETS_PREFIX):]
            if self.dev_tools is not None and self.dev_tools.api_docs(self.config.driver):
                if (response := self.dev_tools.asset(name)) is not None:
                    return response
            raise HTTPException(404)
        if self.live is not None:
            if self._live_resource_denied(path):
                raise HTTPException(404)
            return self.live.relay_http(request, path)
        if self.assets is None:
            raise HTTPException(404)
        return self.assets.serve(path, head=request.method == "HEAD")

    async def _health(self) -> Response:
        payload: dict[str, Any] = {
            "ok": True,
            "service": "mobe-gui",
            "mode": "production" if self.live is None else "development",
            "dataMode": "hosted",
            "driver": self.config.driver,
            "backendConfigured": True,
            "session": "launch-required",
            "devTools": self.dev_tools is not None,
        }
        if self.assets is not None:
            payload.update(self.assets.health())
        return json_reply(200, payload)

    def _live_resource_denied(self, path: str) -> bool:
        return path == DOCS_PATH or (self.dev_tools is None and is_tool_path(unquote(path)))

    async def _host_failure(self, request: Request, failure: HostFailure) -> Response:
        route = request.scope.get("route")
        with suppress(Exception):
            log_session_refusal(failure, route=route.name if route else "daemon.other", now_ms=self.clock.now_ms())
        if failure.method is None and (method := _method_label(raw_target_path(request.scope))) is not None:
            failure = failure.but(method=method)
        return _request_failure(request.scope, failure)

    async def _http_failure(self, request: Request, failure: HTTPException) -> Response:
        path = raw_target_path(request.scope)
        method = _method_label(path)
        if failure.status_code == 404 or (method is not None and METHOD_NAME.fullmatch(method) is None):
            missing = _daemon_missing(path) if path.startswith("/daemon/") else HostFailure(404, "NOT_FOUND", "not found")
            return _request_failure(request.scope, missing)
        return _request_failure(
            request.scope,
            HostFailure(405, "HTTP_METHOD_NOT_ALLOWED", "method not allowed", method=method),
            failure.headers,
        )

    def _read_authority(self) -> HostConfig:
        try:
            return self.authority.read()
        except AuthorityUnavailable:
            raise HostFailure(
                503, "GUI_AUTHORITY_UNAVAILABLE", "the launcher authority is unavailable"
            ) from None

    def _assert_current(self, config: HostConfig) -> None:
        try:
            same = self._read_authority() is config
        except HostFailure:
            same = False
        if not same:
            raise HostFailure(
                409,
                "GUI_SESSION_CHANGED",
                "the backend authority changed; refresh the view without replaying the operation",
            )

    def _authenticate(self, request: Request, *, touch: bool = True) -> GuiSession:
        return self.store.validate(single_header(request.headers, "x-mobe-view"), single_header(request.headers, "x-mobe-generation"), touch=touch)

    def _require_csrf(self, request: Request, session: GuiSession, method: str | None = None) -> None:
        if not self.store.csrf_matches(session, single_header(request.headers, "x-mobe-csrf")):
            raise HostFailure(
                403,
                "CSRF_REJECTED",
                "the mutation CSRF value is missing or no longer current",
                method=method,
            )

    def _require_pin(self, request: Request, session: GuiSession, method: str | None = None) -> None:
        candidate = single_header(request.headers, "x-mobe-catalog-digest")
        if candidate is not None and candidate != session.catalog_digest:
            raise HostFailure(
                409,
                "CATALOG_MISMATCH",
                "the browser catalog digest differs from the session pin",
                method=method,
            )

    def _session_reply(
        self,
        config: HostConfig,
        authority: SessionAuthority,
        session: GuiSession,
        request_id: str,
    ) -> Response:
        catalog = {
            "digest": authority.catalog_digest,
            "declarationDigest": authority.declaration_digest,
            "backendEpoch": authority.backend_epoch,
            "httpContractVersion": authority.http_contract_version,
            "catalogVersion": authority.catalog_version,
            "methodCount": len(authority.methods),
            "methods": [
                {"name": m.name, "callable": m.callable, "state": m.state, "mutates": m.mutates, **({"mode": "server-stream"} if m.stream else {})}
                for m in authority.methods
            ],
        }
        if authority.backend_phase is not None:
            catalog["backendPhase"] = authority.backend_phase
        fields = {
            "driver": authority.driver,
            "phase": authority.phase,
            "view": session.view,
            "generation": session.generation,
            "csrf": session.csrf,
            "sessionContract": SESSION_CONTRACT,
            "principal": principal_view(config, session),
            "catalog": catalog,
        }
        if self.dev_tools is not None:
            fields["devTools"] = self.dev_tools.capability(authority.driver)
        return success_reply(request_id, fields)

    async def _open_session(self, request: Request) -> Response:
        config = self._read_authority()
        request_id = request.state.request_id
        body, _ = await json_object(request, MAX_SESSION_BYTES)
        grant = body.get("grant")
        if "grant" in body:
            if len(body) != 1 or not isinstance(grant, str) or not grant:
                raise HostFailure(
                    400, ipc_errors.INVALID_REQUEST, 'an initial session body is exactly {"grant":"<one-time grant>"}'
                )
        elif body:
            raise HostFailure(400, ipc_errors.INVALID_REQUEST, "a refresh body must be an empty JSON object")
        _require_contract_version(request)
        if isinstance(grant, str):
            if self.store.grant_status(grant) != "ok":
                raise _grant_invalid()
            authority = await self.upstream.describe(config)
            self._assert_current(config)
            _, session = self.store.mint(grant, authority)
            if session is None:
                raise _grant_invalid()
            self.launch.grant_consumed()
            if self._on_grant_consumed is not None:
                self._on_grant_consumed()
            return self._session_reply(config, authority, session, request_id)
        view = single_header(request.headers, "x-mobe-view")
        self.store.require_view(view)
        authority = await self.upstream.describe(config)
        self._assert_current(config)
        return self._session_reply(config, authority, self.store.refresh(view, authority), request_id)

    async def _status(self, request: Request) -> Response:
        self._read_authority()
        view = single_header(request.headers, "x-mobe-view")
        self.store.require_view(view)
        body, _ = await json_object(request, MAX_SESSION_BYTES)
        if body:
            raise HostFailure(400, ipc_errors.INVALID_REQUEST, "session status takes no authority fields")
        self._read_authority()
        generation = single_header(request.headers, "x-mobe-generation")
        return success_reply(request.state.request_id, self.store.status(view, generation))

    async def _openapi(self, request: Request) -> Response:
        config = self._read_authority()
        if config.driver != "daemon":
            raise HTTPException(404)
        self._authenticate(request)
        document = await self.upstream.schema(config)
        self._assert_current(config)
        self._authenticate(request, touch=False)
        return json_reply(200, document, {"x-mobe-request-id": request.state.request_id})

    async def _logout(self, request: Request) -> Response:
        config = self._read_authority()
        session = self._authenticate(request, touch=False)
        self._require_csrf(request, session)
        await json_object(request, MAX_SESSION_BYTES)
        self._assert_current(config)
        self.store.revoke_view(self._authenticate(request, touch=False))
        return success_reply(request.state.request_id, {"revoked": True})

    async def _ready(self, request: Request) -> Response:
        return await self._read_route(request, ready=True)

    async def _catalog(self, request: Request) -> Response:
        return await self._read_route(request, ready=False)

    async def _read_route(self, request: Request, *, ready: bool) -> Response:
        config = self._read_authority()
        request_id = request.state.request_id
        session = self._authenticate(request)
        self._require_pin(request, session)
        if config.driver == "contract-mock":
            return self._mock_read(config, session, ready, request_id)
        result = await self.upstream.relay(
            config,
            path="/readyz" if ready else f"{REQUEST_PREFIX}{_query_suffix(request)}",
            method="GET",
            incoming_request_id=single_header(request.headers, "x-mobe-request-id"),
            body=None,
            write=False,
            pinned_digest=session.catalog_digest,
            expected_method=None,
            fallback_request_id=request_id,
        )
        self._assert_current(config)
        self._authenticate(request, touch=False)
        return relay_reply(result.status, result.headers, result.body)

    def _mock_read(self, config: HostConfig, session: GuiSession, ready: bool, request_id: str) -> Response:
        digest = {"x-mobe-catalog-digest": session.catalog_digest}
        if ready:
            return success_reply(
                request_id,
                {
                    "ready": True,
                    "transport": "ready",
                    "driver": "contract-mock",
                    "backend": {"available": True, "epoch": session.backend_epoch},
                    "catalog": {
                        "fresh": True,
                        "catalogDigest": session.catalog_digest,
                        "declarationDigest": session.declaration_digest,
                    },
                },
                digest,
            )
        payload = {
            "schemaVersion": 1,
            "ok": True,
            "requestId": request_id,
            "httpContractVersion": session.http_contract_version,
            "catalogVersion": session.catalog_version,
            "catalogDigest": session.catalog_digest,
            "declarationDigest": session.declaration_digest,
            "generatedFrom": "contract-mock",
            "backend": {"kind": "contract-mock", "epoch": session.backend_epoch},
            "principal": principal_view(config, session),
            "methods": [
                {
                    "name": m.name,
                    "path": f"{REQUEST_PREFIX}/{m.name}",
                    "state": m.state,
                    "callable": m.callable,
                    "mutates": m.mutates,
                    **({"mode": "server-stream"} if m.stream else {}),
                }
                for m in session.methods.values()
            ],
        }
        return json_reply(200, payload, {"x-mobe-request-id": request_id, **digest})

    async def _method(self, request: Request, method: str) -> Response:
        if METHOD_NAME.fullmatch(method) is None:
            raise HTTPException(404)
        name = method
        config = self._read_authority()
        request_id = request.state.request_id
        session = self._authenticate(request)
        metadata = session.methods.get(name)
        if metadata is None:
            raise HostFailure(404, ipc_errors.METHOD_NOT_FOUND, "the method is not present in the pinned catalog")
        if not metadata.callable:
            raise HostFailure(
                409, "METHOD_NOT_CALLABLE", "the method is present in the pinned catalog but is not callable"
            )
        self._require_pin(request, session, name)
        write = metadata.mutates
        if write:
            self._require_csrf(request, session, name)
        params, raw = await json_object(request, MAX_REQUEST_BYTES, name)
        self._assert_current(config)
        self._authenticate(request, touch=False)
        path = f"{REQUEST_PREFIX}/{name}{_query_suffix(request)}"
        if metadata.stream:
            if write or single_header(request.headers, "accept") != "text/event-stream" or not single_header(request.headers, "x-mobe-catalog-digest"):
                raise HostFailure(400, ipc_errors.INVALID_ARGUMENT, "expected a pinned read-only stream")

            def validate() -> None:
                self._assert_current(config)
                if self._authenticate(request, touch=False) is not session:
                    raise HostFailure(409, "GUI_SESSION_CHANGED", "subscription session changed")

            return StreamReply(self.upstream, config, session, request_id, path, name, raw, validate, self.streams)
        if name == "org.join.confirm":
            operation = params.get("operationId")
            if (
                set(params) != {"operationId"} or not isinstance(operation, str)
                or session.checked_invites.pop(operation, 0) <= self.store.now
            ):
                raise HostFailure(409, "INVITE_INVALID", "Check the invitation again.")
        def mark_write_sent() -> None:
            request.state.write_may_have_been_sent = True

        result = await self.upstream.relay(
            config,
            path=path,
            method="POST",
            incoming_request_id=single_header(request.headers, "x-mobe-request-id"),
            body=raw,
            write=write,
            pinned_digest=session.catalog_digest,
            expected_method=name,
            fallback_request_id=request_id,
            timeout=None
            if metadata.timeout_seconds is None
            else metadata.timeout_seconds + DECLARED_DEADLINE_MARGIN_SECONDS,
            on_send=mark_write_sent if write else None,
        )
        self._assert_current(config)
        self._authenticate(request, touch=False)
        if name == "org.join.preview" and result.status == 200:
            payload = json.loads(result.body)
            if payload.get("ok") is False:
                return relay_reply(result.status, result.headers, result.body)
            preview = payload["result"]
            expires = preview["expiresAtMs"]
            if expires <= self.store.now:
                raise HostFailure(409, "INVITE_INVALID", "Check the invitation again.")
            while len(session.checked_invites) >= 64:
                session.checked_invites.pop(next(iter(session.checked_invites)))
            session.checked_invites[preview["operationId"]] = expires
        return relay_reply(result.status, result.headers, result.body)


def _query_suffix(request: Request) -> str:
    query = raw_query(request.scope)
    return f"?{query}" if query else ""


def build_app(
    config: HostConfig,
    assets: Resources | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock | None = None,
    tokens: Callable[[], str] = random_token,
    on_grant_consumed: Callable[[], None] | None = None,
    live: LiveUpstream | None = None,
    dev_tools: DevTools | None = None,
    authority: Callable[[], HostConfig] | None = None,
) -> FastAPI:
    """Build the host application; ``transport`` and ``clock`` are test seams.

    ``authority`` is an in-process source of immutable ``HostConfig`` values
    (the daemon driver served in this process).
    """
    host = HostApp(
        config,
        assets,
        upstream=UpstreamClient(transport=transport),
        clock=clock or SystemClock(),
        tokens=tokens,
        on_grant_consumed=on_grant_consumed,
        live=live,
        dev_tools=dev_tools,
        authority=authority,
    )
    app = FastAPI(
        lifespan=host.lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        redirect_slashes=False,
    )
    app.add_middleware(_Admission)
    app.add_exception_handler(HostFailure, host._host_failure)
    app.add_exception_handler(HTTPException, host._http_failure)
    app.post(SESSION_PATH, name="session.open")(host._open_session)
    app.post(f"{SESSION_PATH}/status", name="session.status")(host._status)
    app.post(f"{SESSION_PATH}/logout", name="session.logout")(host._logout)
    app.get("/daemon/readyz", name="daemon.readyz")(host._ready)
    app.get(REQUEST_PREFIX, name="daemon.catalog")(host._catalog)
    app.post(f"{REQUEST_PREFIX}/{{method}}", name="daemon.method")(host._method)
    if dev_tools is not None and config.driver == "daemon":
        app.get(SCHEMA_PATH, name="daemon.openapi")(host._openapi)
        if dev_tools.api_docs(config.driver):
            app.api_route(DOCS_PATH, methods=["GET", "HEAD"], response_class=Response)(dev_tools.page)
    app.api_route(HEALTH_PATH, methods=["GET", "HEAD"])(host._health)
    app.websocket("/{path:path}")(host._websocket)
    app.router.default = request_response(host._resource)
    return app
