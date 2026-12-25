"""Mobile whitelist catalog projection, Hello handshake, pairing, RPC, and SSE stream admission.

Decision (owner 2026-12-23, #2429): a paired phone has the page's methods and rules; the
``paired`` package serves every phone that negotiates ``method-metadata-v1``.  The ``LEGACY_``
lists and the rules beside them are only for a phone that does not.  They stay as they are
because app 0.5.6.2 puts an ``idempotencyKey`` into every write and waits only 15 seconds: with
the whole table, most writes would be refused and slow ones reported as lost.  No method is
added to these lists.  Remove them when that app version is no longer supported.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from jsonschema import FormatChecker

from mobe import __version__
from mobe.kernel import (
    DaemonRequestError,
    MethodSpec,
    SchemaValidator,
    canonical_user_uri,
    ipc_errors,
    is_identity_id_segment,
    project_http_params_schema,
)

from ...ipc.page import PageSession
from ...ports import MobilePort
from ..daemon.readiness import READINESS_PROBES
from .codec import TARGET_HOST_RE, canonical_json_bytes, derive_target_host
from .methods import _live_server_public, _store
from .paired import (
    CAPABILITY_METHOD_METADATA,
    build_paired_catalog,
    handle_paired_call,
    paired_page,
)
from .state import MobileAccessError
from .wire import (
    HELLO_REQUEST_ID_RE,
    INTERFACE_VERSION,
    MAX_REQUEST_PARAMS_BYTES,
    MAX_RESPONSE_RESULT_BYTES,
    OPERATION_KEY_RE,
    PAIR_REQUEST_ID_RE,
    RPC_REQUEST_ID_RE,
    WIRE_PROTOCOL,
    check_protocol_version,
    compute_catalog_digest,
    compute_method_revision,
    error_frame,
    safe_request_id,
)
from .stream import (
    DEFAULT_STREAM_WRITE_TIMEOUT_SECONDS as DEFAULT_STREAM_WRITE_TIMEOUT_SECONDS,
    MAX_SSE_FRAME_BYTES as MAX_SSE_FRAME_BYTES,
    MAX_STREAM_DURATION_SECONDS as MAX_STREAM_DURATION_SECONDS,
    serve_stream_request as serve_stream_request,
)

if TYPE_CHECKING:
    from ..registry import MethodRegistry

INVALID_RESPONSE = "INVALID_RESPONSE"
CAPABILITY_SERVER_STREAM = "server-stream"
CAPABILITY_OWNER_NAME = "owner-name"
LEGACY_MOBILE_WHITELIST: tuple[str, ...] = (
    "conversations.get",
    "conversations.history",
    "conversations.list",
    "conversations.post",
    "daemon.status",
    "message.send",
    "message.send.key_lookup",
    "targets",
)
LEGACY_MOBILE_WHITELIST_SET = frozenset(LEGACY_MOBILE_WHITELIST)
LEGACY_MOBILE_STREAM_WHITELIST: tuple[str, ...] = ("daemon.subscribe",)
LEGACY_MOBILE_STREAM_WHITELIST_SET = frozenset(LEGACY_MOBILE_STREAM_WHITELIST)
LEGACY_VERIFIED_WRITES: tuple[str, ...] = ("conversations.post", "message.send")
FORBIDDEN_IDENTITY_FIELDS: frozenset[str] = frozenset(
    {"actor", "from", "onBehalfOf", "operator", "principal", "owner", "sessionRef"}
)

_PAIR_KEYS = frozenset(
    {"wire", "type", "requestId", "targetHost", "secret", "clientPublic", "installationName", "interfaceVersion"}
)
_PAIR_STATUS_KEYS = frozenset(
    {"wire", "type", "requestId", "targetHost", "secret", "clientPublic", "interfaceVersion"}
)
_HELLO_KEYS = frozenset({"wire", "type", "requestId", "interfaceVersion", "targetHost", "bearer"})
_HELLO_ALLOWED_KEYS = _HELLO_KEYS | frozenset({"capabilities"})
_RPC_REQUIRED_KEYS = frozenset({"wire", "type", "requestId", "method", "params"})
_RPC_ALLOWED_KEYS = _RPC_REQUIRED_KEYS | frozenset({"revision", "operationKey"})

TargetHostResolver = Callable[[MobilePort, str], str | None]

_VALIDATOR_LOCK = threading.Lock()
_SCHEMA_VALIDATORS: dict[tuple[str, str], SchemaValidator] = {}
_FORMAT_CHECKER = FormatChecker()


@dataclass(frozen=True, slots=True)
class HelloSession:
    """Verified per-stream binding context; re-checked against MobileAccessStore every frame.

    ``generation`` counts every pairing change on this computer.  It is 0, not compared, for a
    session with method metadata: only the pairing of this phone, ``binding_id``, decides there.
    ``page`` is the page session of such a connection; the listener opens and ends it.
    """

    bearer: str
    peer_public: str
    binding_id: str
    owner_uid: str
    target_host: str
    capabilities: frozenset[str] = frozenset()
    generation: int = 0
    page: PageSession | None = None


def _default_registry() -> MethodRegistry:
    from ..registry import METHOD_REGISTRY

    return METHOD_REGISTRY


def _to_plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _to_plain_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain_json(item) for item in value]
    return value


def project_mobile_params_schema(spec: MethodSpec) -> dict[str, Any]:
    """Strip identity fields and keep mobile direct sends and the target directory limited to agents."""

    constraints = spec.http_binding.params_constraints if spec.http_binding is not None else None
    if spec.name == "message.send" and constraints is not None:
        from ..message.send.specs import agent_recipient_schema

        constraints = _to_plain_json(constraints)
        constraints["properties"]["to"]["items"] = agent_recipient_schema()
    projected = _to_plain_json(project_http_params_schema(spec.params_schema, constraints))
    properties = projected.get("properties")
    if isinstance(properties, dict):
        for field in FORBIDDEN_IDENTITY_FIELDS:
            properties.pop(field, None)
    if spec.name == "targets" and isinstance(properties, dict):
        properties["kind"] = {"const": "agent"}
        projected["required"] = ["kind"]
    required = projected.get("required")
    if isinstance(required, list):
        filtered = [field for field in required if field not in FORBIDDEN_IDENTITY_FIELDS]
        if filtered:
            projected["required"] = filtered
        else:
            projected.pop("required", None)
    return projected


def _validator_for(cache_key: tuple[str, str], schema: Mapping[str, Any]) -> SchemaValidator:
    with _VALIDATOR_LOCK:
        validator = _SCHEMA_VALIDATORS.get(cache_key)
        if validator is None:
            validator = SchemaValidator(dict(schema), format_checker=_FORMAT_CHECKER)
            _SCHEMA_VALIDATORS[cache_key] = validator
        return validator


def _mobile_method_readiness(app: MobilePort, spec: MethodSpec) -> tuple[str, bool]:
    if not _is_restore_done(app):
        return "not-ready", False
    if spec.mode == "server-stream" and app.open_subscription is None:
        return "not-ready", False
    binding = spec.effective_http_binding
    readiness = binding.readiness if binding is not None else None
    if readiness is not None:
        probe = READINESS_PROBES.get(readiness)
        if probe is None or not probe(app):
            return "not-ready", False
    return "available", True


def _method_projection(spec: MethodSpec) -> tuple[dict[str, Any], dict[str, Any], str]:
    params_schema = project_mobile_params_schema(spec)
    result_schema = _to_plain_json(spec.result_schema)
    revision = compute_method_revision(spec.name, spec.mutates, params_schema, result_schema, mode=spec.mode)
    return params_schema, result_schema, revision


def _parse_requested_capabilities(frame: Mapping[str, Any]) -> tuple[str, ...] | None:
    if "capabilities" not in frame:
        return ()
    raw = frame.get("capabilities")
    if not isinstance(raw, list):
        return None
    seen: set[str] = set()
    parsed: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or item in seen:
            return None
        seen.add(item)
        parsed.append(item)
    return tuple(parsed)


def _negotiate_capabilities(
    app: MobilePort, requested: Collection[str], registry: MethodRegistry,
) -> tuple[str, ...]:
    """Each capability is decided alone; an unknown name is ignored."""

    offered = {
        CAPABILITY_SERVER_STREAM: all(registry.get(name) is not None for name in LEGACY_MOBILE_STREAM_WHITELIST),
        CAPABILITY_METHOD_METADATA: paired_page(app) is not None,
    }
    return tuple(name for name, available in offered.items() if available and name in requested)


def build_mobile_catalog(
    app: MobilePort,
    *,
    registry: MethodRegistry | None = None,
    capabilities: Collection[str] = (),
) -> tuple[str, list[dict[str, Any]]]:
    """Build the sorted mobile catalog and its canonical catalogDigest."""

    active_registry = registry or _default_registry()
    include_streams = CAPABILITY_SERVER_STREAM in capabilities
    names = sorted((*LEGACY_MOBILE_WHITELIST, *LEGACY_MOBILE_STREAM_WHITELIST)) if include_streams else list(LEGACY_MOBILE_WHITELIST)
    methods: list[dict[str, Any]] = []
    for name in names:
        bound = active_registry.get(name)
        if bound is None:
            raise DaemonRequestError(ipc_errors.DAEMON_ERROR, f"whitelisted method missing: {name}")
        spec = bound.spec
        params_schema, result_schema, revision = _method_projection(spec)
        state, is_callable = _mobile_method_readiness(app, spec)
        entry: dict[str, Any] = {
            "name": spec.name,
            "callable": is_callable,
            "state": state,
            "mutates": bool(spec.mutates),
            "revision": revision,
            "paramsSchema": params_schema,
            "resultSchema": result_schema,
        }
        if spec.mode != "unary":
            entry["mode"] = spec.mode
        methods.append(entry)
    return compute_catalog_digest(methods), methods


def _is_restore_done(app: MobilePort) -> bool:
    is_ready = app.is_restore_complete
    return is_ready is None or bool(is_ready())


def _serving_owner_uid(app: MobilePort) -> str | None:
    trusted_fn = app.trusted_owner_uid
    owner_uid = trusted_fn() if trusted_fn is not None else None
    return owner_uid.strip() if isinstance(owner_uid, str) and owner_uid.strip() else None


def _owner_display_name(app: MobilePort, owner_uid: str) -> str | None:
    """Return the account's username, or None when only its opaque id is known."""

    read = app.mobile_owner_name
    name = read() if read is not None else None
    name = name.strip() if isinstance(name, str) else ""
    bare = name.lower().removeprefix("user:")
    key, own = (value.removeprefix("u.").replace("-", "") for value in (bare, owner_uid.lower()))
    return None if not key or key == own or is_identity_id_segment(bare) else name


def resolve_expected_target_host(
    app: MobilePort, owner_uid: str, *, resolver: TargetHostResolver | None = None
) -> str | None:
    """Resolve the current targetHost from live forwarding serverPublic and owner UID."""

    if resolver is not None:
        return resolver(app, owner_uid)
    server_public = _live_server_public(app)
    return None if server_public is None else derive_target_host(owner_uid, server_public)


def _check_pair_envelope(
    app: MobilePort,
    frame: Mapping[str, Any],
    expected_keys: frozenset[str],
    expected_type: str,
    resolver: TargetHostResolver | None,
) -> tuple[str, str | None, dict[str, Any] | None]:
    req_id = safe_request_id(frame)
    ver_err = check_protocol_version(frame, require_interface_version=True)
    if ver_err is not None:
        return req_id, None, error_frame(
            request_id=req_id, code=ipc_errors.VERSION_MISMATCH,
            message="incompatible mobile protocol version", data=ver_err,
        )
    raw_id = frame.get("requestId")
    if not isinstance(raw_id, str) or not PAIR_REQUEST_ID_RE.fullmatch(raw_id):
        return req_id, None, error_frame(
            request_id=req_id, code=ipc_errors.INVALID_ARGUMENT, message="invalid requestId"
        )
    if frame.get("type") != expected_type or set(frame) != expected_keys:
        return raw_id, None, error_frame(
            request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT, message="invalid pairing frame schema"
        )
    if not _is_restore_done(app):
        return raw_id, None, error_frame(
            request_id=raw_id, code=ipc_errors.DAEMON_RESTORING, message="daemon restore is in progress"
        )
    owner_uid = _serving_owner_uid(app)
    expected_host = None if owner_uid is None else resolve_expected_target_host(app, owner_uid, resolver=resolver)
    if expected_host is None:
        return raw_id, None, error_frame(
            request_id=raw_id, code=ipc_errors.TARGET_NOT_FOUND,
            message="host target is unavailable", data={"reason": "target-mismatch"},
        )
    return raw_id, expected_host, None


def handle_pair_frame(
    app: MobilePort,
    frame: Mapping[str, Any],
    *,
    peer_public: str,
    expected_target_host_resolver: TargetHostResolver | None = None,
) -> dict[str, Any]:
    """Validate and process one PairRequest frame over a PROXY v2 stream."""

    req_id, expected_host, err = _check_pair_envelope(
        app, frame, _PAIR_KEYS, "pair", expected_target_host_resolver
    )
    if err is not None:
        return err
    assert expected_host is not None
    try:
        result = _store(app).handle_pair_request(
            target_host=frame["targetHost"],
            secret=frame["secret"],
            client_public=frame["clientPublic"],
            installation_name=frame["installationName"],
            tunnel_public=peer_public,
            expected_target_host=expected_host,
        )
    except (MobileAccessError, DaemonRequestError) as error:
        return error_frame(request_id=req_id, code=error.code, message=str(error), data=error.data)
    return {
        "wire": WIRE_PROTOCOL, "type": "pair-response", "requestId": req_id, "ok": True,
        "status": result.status, "generation": result.generation,
        "expiresAtMs": result.expires_at_ms, "daemonVersion": __version__,
    }


def handle_pair_status_frame(
    app: MobilePort,
    frame: Mapping[str, Any],
    *,
    peer_public: str,
    expected_target_host_resolver: TargetHostResolver | None = None,
) -> dict[str, Any]:
    """Validate and process one PairStatusRequest frame over a PROXY v2 stream."""

    req_id, expected_host, err = _check_pair_envelope(
        app, frame, _PAIR_STATUS_KEYS, "pair-status", expected_target_host_resolver
    )
    if err is not None:
        return err
    assert expected_host is not None
    try:
        result = _store(app).handle_pair_status(
            target_host=frame["targetHost"],
            secret=frame["secret"],
            client_public=frame["clientPublic"],
            tunnel_public=peer_public,
            expected_target_host=expected_host,
        )
    except (MobileAccessError, DaemonRequestError) as error:
        return error_frame(request_id=req_id, code=error.code, message=str(error), data=error.data)
    payload: dict[str, Any] = {
        "wire": WIRE_PROTOCOL, "type": "pair-status-response", "requestId": req_id, "ok": True,
        "status": result.status, "generation": result.generation,
        "expiresAtMs": result.expires_at_ms, "daemonVersion": __version__,
    }
    if result.status == "confirmed" and result.bearer is not None:
        payload["bearer"] = result.bearer
    return payload


def handle_hello(
    app: MobilePort,
    frame: Mapping[str, Any],
    *,
    peer_public: str,
    registry: MethodRegistry | None = None,
    expected_target_host_resolver: TargetHostResolver | None = None,
) -> tuple[HelloSession | None, dict[str, Any]]:
    """Validate a Hello handshake frame and return (HelloSession, HelloOk | error frame)."""

    req_id = safe_request_id(frame)
    ver_err = check_protocol_version(frame, require_interface_version=True)
    if ver_err is not None:
        return None, error_frame(
            request_id=req_id, code=ipc_errors.VERSION_MISMATCH,
            message="incompatible mobile protocol version", data=ver_err,
        )
    raw_id = frame.get("requestId")
    if not isinstance(raw_id, str) or not HELLO_REQUEST_ID_RE.fullmatch(raw_id):
        return None, error_frame(request_id=req_id, code=ipc_errors.INVALID_ARGUMENT, message="invalid hello requestId")
    keys = set(frame)
    if frame.get("type") != "hello" or not _HELLO_KEYS.issubset(keys) or not keys.issubset(_HELLO_ALLOWED_KEYS):
        return None, error_frame(request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT, message="invalid hello schema")
    requested_caps = _parse_requested_capabilities(frame)
    if requested_caps is None:
        return None, error_frame(request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT, message="invalid hello capabilities")
    target_host, bearer = frame.get("targetHost"), frame.get("bearer")
    if not isinstance(target_host, str) or not TARGET_HOST_RE.fullmatch(target_host) or not isinstance(bearer, str):
        return None, error_frame(request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT, message="invalid hello fields")
    if not _is_restore_done(app):
        return None, error_frame(request_id=raw_id, code=ipc_errors.DAEMON_RESTORING, message="daemon restoring")
    owner_uid = _serving_owner_uid(app)
    if owner_uid is None:
        return None, error_frame(
            request_id=raw_id, code=ipc_errors.CALLER_NOT_AUTHORIZED,
            message="serving owner unavailable", data={"reason": "owner-changed"},
        )
    expected_host = resolve_expected_target_host(app, owner_uid, resolver=expected_target_host_resolver)
    if expected_host is None or target_host != expected_host:
        return None, error_frame(
            request_id=raw_id, code=ipc_errors.TARGET_NOT_FOUND,
            message="targetHost mismatch", data={"reason": "target-mismatch"},
        )
    active_registry = registry or _default_registry()
    negotiated_caps = _negotiate_capabilities(app, requested_caps, active_registry)
    page = paired_page(app) if CAPABILITY_METHOD_METADATA in negotiated_caps else None
    verified_writes = list(LEGACY_VERIFIED_WRITES)
    try:
        binding = _store(app).authenticate_bearer(
            bearer=bearer, tunnel_public=peer_public,
            current_owner_uid=owner_uid, expected_target_host=expected_host,
        )
        if page is not None:
            catalog_digest, methods, verified_writes = build_paired_catalog(
                app, page, streams=CAPABILITY_SERVER_STREAM in negotiated_caps
            )
        else:
            catalog_digest, methods = build_mobile_catalog(
                app, registry=active_registry, capabilities=negotiated_caps
            )
    except (MobileAccessError, DaemonRequestError) as error:
        return None, error_frame(request_id=raw_id, code=error.code, message=str(error), data=error.data)
    session = HelloSession(
        bearer,
        peer_public,
        binding.binding_id,
        binding.owner_uid,
        expected_host,
        frozenset(negotiated_caps),
        binding.generation if page is None else 0,
    )
    reply: dict[str, Any] = {
        "wire": WIRE_PROTOCOL, "type": "hello-ok", "requestId": raw_id, "ok": True,
        "interfaceVersion": INTERFACE_VERSION, "generation": binding.generation,
        "ownerScope": binding.owner_uid, "daemonVersion": __version__,
        "catalogDigest": catalog_digest, "methods": methods, "verifiedWrites": verified_writes,
    }
    if negotiated_caps:
        reply["capabilities"] = list(negotiated_caps)
    if CAPABILITY_OWNER_NAME in requested_caps:
        owner_name = _owner_display_name(app, binding.owner_uid)
        if owner_name is not None:
            reply["ownerName"] = owner_name
    return session, reply


def _rpc_err(
    request_id: str,
    code: str,
    message: str,
    *,
    method: str | None = None,
    dispatch: str = "not-dispatched",
    data: Any = None,
    close: bool = False,
) -> tuple[dict[str, Any], bool]:
    return error_frame(
        request_id=request_id, code=code, message=message, dispatch=dispatch, data=data, method=method
    ), close


def _map_invoke_error(
    error: Exception, *, request_id: str, method: str, declared_codes: frozenset[str]
) -> tuple[dict[str, Any], bool]:
    underlying = error.__cause__ or error.__context__
    transient = (
        error
        if isinstance(error, ipc_errors.TransientDaemonError)
        else underlying
        if isinstance(underlying, ipc_errors.TransientDaemonError)
        else None
    )
    if isinstance(transient, ipc_errors.DaemonRestoringError):
        return _rpc_err(request_id, ipc_errors.DAEMON_RESTORING, "daemon restore is in progress", method=method)
    if (
        isinstance(transient, ipc_errors.IpcTimeoutError)
        or isinstance(error, TimeoutError)
        or isinstance(underlying, TimeoutError)
    ):
        return _rpc_err(
            request_id, ipc_errors.IPC_TIMEOUT, "request timed out",
            method=method, dispatch="unknown", close=True,
        )
    if transient is not None:
        return _rpc_err(
            request_id, transient.code, str(transient) or "daemon temporarily unavailable",
            method=method, dispatch="unknown", close=True,
        )
    if isinstance(error, DaemonRequestError):
        if error.code == INVALID_RESPONSE or "result do not match the declared schema" in str(error):
            return _rpc_err(
                request_id, INVALID_RESPONSE, "daemon returned an invalid response",
                method=method, dispatch="unknown", close=True,
            )
        if error.code in declared_codes:
            return _rpc_err(
                request_id, error.code, str(error),
                method=method, dispatch="dispatched", data=error.data,
            )
    return _rpc_err(
        request_id, ipc_errors.DAEMON_ERROR, "daemon request failed",
        method=method, dispatch="unknown", close=True,
    )


def handle_rpc_request(
    app: MobilePort,
    session: HelloSession,
    frame: Mapping[str, Any],
    *,
    registry: MethodRegistry | None = None,
    expected_target_host_resolver: TargetHostResolver | None = None,
    peer_gone: Callable[[], bool] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Execute the 6-step mobile admission pipeline for one RPC Request frame.

    ``peer_gone`` ends the wait for a page method; the older list runs on the caller's thread.
    """

    req_id = safe_request_id(frame)
    ver_err = check_protocol_version(frame, require_interface_version=False)
    if ver_err is not None:
        return _rpc_err(req_id, ipc_errors.VERSION_MISMATCH, "incompatible protocol version", data=ver_err, close=True)
    raw_id = frame.get("requestId")
    if not isinstance(raw_id, str) or not RPC_REQUEST_ID_RE.fullmatch(raw_id):
        return _rpc_err(req_id, ipc_errors.INVALID_ARGUMENT, "invalid requestId", close=True)
    keys = set(frame)
    if frame.get("type") != "request" or not _RPC_REQUIRED_KEYS.issubset(keys) or not keys.issubset(_RPC_ALLOWED_KEYS):
        return _rpc_err(raw_id, ipc_errors.INVALID_ARGUMENT, "invalid request frame schema", close=True)
    rpc_name = frame.get("method")
    if not isinstance(rpc_name, str) or not rpc_name:
        return _rpc_err(raw_id, ipc_errors.INVALID_ARGUMENT, "invalid method name")

    if not _is_restore_done(app):
        return _rpc_err(raw_id, ipc_errors.DAEMON_RESTORING, "daemon restore is in progress", method=rpc_name)
    owner_uid = _serving_owner_uid(app)
    if owner_uid is None:
        return _rpc_err(
            raw_id, ipc_errors.CALLER_NOT_AUTHORIZED, "serving owner unavailable",
            method=rpc_name, data={"reason": "owner-changed"},
        )
    expected_host = resolve_expected_target_host(app, owner_uid, resolver=expected_target_host_resolver)
    if expected_host is None or expected_host != session.target_host:
        return _rpc_err(
            raw_id, ipc_errors.TARGET_NOT_FOUND, "targetHost mismatch",
            method=rpc_name, data={"reason": "target-mismatch"},
        )
    try:
        binding = _store(app).authenticate_bearer(
            bearer=session.bearer, tunnel_public=session.peer_public,
            current_owner_uid=owner_uid, expected_target_host=expected_host,
        )
    except (MobileAccessError, DaemonRequestError) as error:
        return _rpc_err(raw_id, error.code, str(error), method=rpc_name, data=error.data)

    if CAPABILITY_METHOD_METADATA in session.capabilities:
        page = paired_page(app)
        if page is None or binding.binding_id != session.binding_id:
            return _rpc_err(
                raw_id, ipc_errors.CALLER_NOT_AUTHORIZED, "this pairing was replaced",
                method=rpc_name, data={"reason": "binding-revoked"},
            )
        return handle_paired_call(
            page, session, frame, streams=CAPABILITY_SERVER_STREAM in session.capabilities, peer_gone=peer_gone,
        )

    if rpc_name in LEGACY_MOBILE_STREAM_WHITELIST_SET:
        if CAPABILITY_SERVER_STREAM in session.capabilities:
            return _rpc_err(
                raw_id, ipc_errors.INVALID_ARGUMENT, "streaming method requires a dedicated stream request",
                method=rpc_name,
            )
        return _rpc_err(raw_id, ipc_errors.METHOD_NOT_FOUND, "unknown method", method=rpc_name)
    if rpc_name not in LEGACY_MOBILE_WHITELIST_SET:
        return _rpc_err(raw_id, ipc_errors.METHOD_NOT_FOUND, "unknown method", method=rpc_name)

    params = frame.get("params")
    if not isinstance(params, dict):
        return _rpc_err(raw_id, ipc_errors.INVALID_ARGUMENT, "params must be an object", method=rpc_name)
    try:
        params_size = len(canonical_json_bytes(params))
    except (TypeError, ValueError):
        return _rpc_err(raw_id, ipc_errors.INVALID_ARGUMENT, "params are not valid JSON", method=rpc_name)
    if params_size > MAX_REQUEST_PARAMS_BYTES:
        return _rpc_err(raw_id, ipc_errors.INVALID_ARGUMENT, "params exceed size limit", method=rpc_name)
    for forbidden in sorted(FORBIDDEN_IDENTITY_FIELDS):
        if forbidden in params:
            return _rpc_err(
                raw_id, ipc_errors.INVALID_ARGUMENT, "identity field is not allowed in mobile params",
                method=rpc_name, data={"field": forbidden},
            )

    active_registry = registry or _default_registry()
    bound = active_registry.get(rpc_name)
    if bound is None:
        return _rpc_err(raw_id, ipc_errors.METHOD_NOT_FOUND, "unknown method", method=rpc_name)
    spec = bound.spec
    params_schema, result_schema, expected_rev = _method_projection(spec)

    if spec.mutates:
        revision = frame.get("revision")
        if not isinstance(revision, str) or not revision:
            return _rpc_err(
                raw_id, ipc_errors.INVALID_ARGUMENT, "revision is required for mutating methods",
                method=rpc_name, data={"field": "revision"},
            )
        op_key = frame.get("operationKey")
        if not isinstance(op_key, str) or not OPERATION_KEY_RE.fullmatch(op_key):
            return _rpc_err(
                raw_id, ipc_errors.INVALID_ARGUMENT, "valid operationKey is required for mutating methods",
                method=rpc_name, data={"field": "operationKey"},
            )
        if "idempotencyKey" in params and params["idempotencyKey"] != op_key:
            return _rpc_err(
                raw_id, ipc_errors.INVALID_ARGUMENT, "operationKey must match params.idempotencyKey",
                method=rpc_name, data={"field": "operationKey"},
            )
        if revision != expected_rev:
            return _rpc_err(
                raw_id, ipc_errors.VERSION_MISMATCH, "method revision mismatch",
                method=rpc_name, data={"method": rpc_name, "expected": expected_rev, "received": revision},
            )
    else:
        if "operationKey" in frame:
            return _rpc_err(
                raw_id, ipc_errors.INVALID_ARGUMENT, "operationKey is only allowed for mutating methods",
                method=rpc_name, data={"field": "operationKey"},
            )
        if "revision" in frame and not isinstance(frame["revision"], str):
            return _rpc_err(
                raw_id, ipc_errors.INVALID_ARGUMENT, "revision must be a string",
                method=rpc_name, data={"field": "revision"},
            )

    if next(_validator_for(("params", expected_rev), params_schema).iter_errors(params), None) is not None:
        return _rpc_err(raw_id, ipc_errors.INVALID_ARGUMENT, "params do not match mobile schema", method=rpc_name)
    if not _is_restore_done(app):
        return _rpc_err(raw_id, ipc_errors.DAEMON_RESTORING, "daemon restore is in progress", method=rpc_name)

    invoke_params = dict(params)
    http_binding = spec.effective_http_binding
    if (
        http_binding is not None
        and http_binding.identity.mode in {"local-owner-selector", "local-owner-user-selector"}
        and http_binding.identity.param
    ):
        owner = app.owner
        if not isinstance(owner, str) or not owner.strip():
            return _rpc_err(
                raw_id, ipc_errors.CALLER_NOT_AUTHORIZED, "serving owner unavailable",
                method=rpc_name, data={"reason": "owner-changed"},
            )
        invoke_params[http_binding.identity.param] = canonical_user_uri(owner)

    declared_codes = frozenset(err.code for err in spec.errors)
    try:
        result = active_registry.invoke(app, rpc_name, invoke_params)
    except Exception as error:
        return _map_invoke_error(error, request_id=raw_id, method=rpc_name, declared_codes=declared_codes)

    try:
        result_bytes = canonical_json_bytes(result)
    except (TypeError, ValueError):
        result_bytes = None
    if (
        result_bytes is None
        or len(result_bytes) > MAX_RESPONSE_RESULT_BYTES
        or next(_validator_for(("result", expected_rev), result_schema).iter_errors(result), None) is not None
    ):
        return _rpc_err(
            raw_id, INVALID_RESPONSE, "daemon returned an invalid response",
            method=rpc_name, dispatch="unknown", close=True,
        )
    return {
        "wire": WIRE_PROTOCOL, "type": "response", "requestId": raw_id, "ok": True,
        "method": rpc_name, "dispatch": "dispatched", "result": result,
    }, False
