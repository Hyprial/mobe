"""Isolated authenticated server-stream admission and SSE frame pump for mobile clients.

Enforces negotiated server-stream capability, protocol version, live peer/binding/
owner/generation revalidation, per-binding single-stream quota and bounded global
mobile SSE capacity so unary writes remain unblocked.
"""

from __future__ import annotations

import io
import json
import select
import threading
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple
import weakref

from mobe.kernel import DaemonRequestError, SchemaValidator, canonical_user_uri, ipc_errors

from ....ports import MobilePort
from ..codec import canonical_json_bytes
from ..methods import _store
from ..paired import CAPABILITY_METHOD_METADATA, bind_paired_stream, paired_page
from ..state import MobileAccessError
from ..wire import (
    MAX_REQUEST_PARAMS_BYTES,
    RPC_REQUEST_ID_RE,
    WIRE_PROTOCOL,
    check_protocol_version,
    error_frame,
    safe_request_id,
    write_frame,
)

if TYPE_CHECKING:
    from ...registry import MethodRegistry
    from ..admission import HelloSession, TargetHostResolver

MAX_SSE_FRAME_BYTES = 4096
DEFAULT_STREAM_WRITE_TIMEOUT_SECONDS = 5.0
MAX_STREAM_DURATION_SECONDS = 1800.0
MAX_MOBILE_SSE_STREAMS_PER_BINDING = 1
MAX_MOBILE_SSE_STREAMS_TOTAL = 16
_SSE_HEARTBEAT_BYTES = b": ping\n\n"
_STREAM_REQUIRED_KEYS = frozenset({"wire", "type", "requestId", "method", "params"})
_STREAM_ALLOWED_KEYS = _STREAM_REQUIRED_KEYS | frozenset({"revision"})


class _StreamShape(NamedTuple):
    result_schema: Mapping[str, Any]
    declared_codes: frozenset[str]
    revision: str


class _MobileStreamQuota:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._total = 0
        self._by_binding: dict[str, int] = {}

    def try_reserve(self, binding_id: str, *, max_per_binding: int, max_total: int) -> bool:
        with self._lock:
            current = self._by_binding.get(binding_id, 0)
            if current >= max_per_binding or self._total >= max_total:
                return False
            self._by_binding[binding_id] = current + 1
            self._total += 1
            return True

    def release(self, binding_id: str) -> None:
        with self._lock:
            current = self._by_binding.get(binding_id, 0)
            if current <= 1:
                self._by_binding.pop(binding_id, None)
            else:
                self._by_binding[binding_id] = current - 1
            if self._total > 0:
                self._total -= 1


_QUOTA_LOCK = threading.Lock()
_APP_QUOTAS: weakref.WeakKeyDictionary[Any, _MobileStreamQuota] = weakref.WeakKeyDictionary()
_FALLBACK_QUOTAS: dict[int, _MobileStreamQuota] = {}


def _quota_for_app(app: MobilePort) -> _MobileStreamQuota:
    with _QUOTA_LOCK:
        try:
            quota = _APP_QUOTAS.get(app)
            if quota is None:
                quota = _MobileStreamQuota()
                _APP_QUOTAS[app] = quota
            return quota
        except TypeError:
            key = id(app)
            quota = _FALLBACK_QUOTAS.get(key)
            if quota is None:
                quota = _MobileStreamQuota()
                _FALLBACK_QUOTAS[key] = quota
            return quota


def _peer_closed_or_sent_data(stream: Any) -> bool:
    probe = getattr(stream, "peer_disconnected", None)
    if callable(probe):
        return bool(probe())
    if not hasattr(stream, "fileno"):
        return False
    try:
        ready, _, errored = select.select([stream], [], [stream], 0.0)
    except (OSError, ValueError, TypeError, io.UnsupportedOperation):
        return True
    return bool(ready or errored)


def _encode_sse_event(
    event: Any,
    *,
    validator: SchemaValidator,
    expected_seq: int,
    requested_conversation_id: str | None,
) -> bytes | None:
    if not isinstance(event, Mapping):
        return None
    if next(validator.iter_errors(event), None) is not None:
        return None
    seq = event.get("seq")
    event_type = event.get("type")
    if type(seq) is not int or seq != expected_seq:
        return None
    if expected_seq == 1:
        if event_type != "reset" or event.get("reason") != "open":
            return None
    elif event_type == "reset" and event.get("reason") == "open":
        return None
    if event_type == "history":
        if requested_conversation_id is None or event.get("conversationId") != requested_conversation_id:
            return None
    try:
        data_line = json.dumps(event, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return None
    if "\n" in data_line or "\r" in data_line:
        return None
    encoded = f"event: {event_type}\ndata: {data_line}\n\n".encode("utf-8")
    if len(encoded) > MAX_SSE_FRAME_BYTES:
        return None
    return encoded


def _write_stream_error(stream: Any, payload: Mapping[str, Any]) -> bool:
    try:
        write_frame(stream, payload)
    except OSError:
        pass
    return False


def _validate_stream_request(
    app: MobilePort,
    session: HelloSession,
    frame: Mapping[str, Any],
    *,
    registry: MethodRegistry | None,
    expected_target_host_resolver: TargetHostResolver | None,
) -> tuple[dict[str, Any] | None, tuple[str, str, dict[str, Any], _StreamShape, str] | None]:
    from ..admission import (
        CAPABILITY_SERVER_STREAM,
        FORBIDDEN_IDENTITY_FIELDS,
        LEGACY_MOBILE_STREAM_WHITELIST_SET,
        LEGACY_MOBILE_WHITELIST_SET,
        _default_registry,
        _is_restore_done,
        _method_projection,
        _serving_owner_uid,
        _validator_for,
        resolve_expected_target_host,
    )

    req_id = safe_request_id(frame)
    ver_err = check_protocol_version(frame, require_interface_version=False)
    if ver_err is not None:
        return error_frame(
            request_id=req_id, code=ipc_errors.VERSION_MISMATCH,
            message="incompatible protocol version", data=ver_err,
        ), None
    raw_id = frame.get("requestId")
    if not isinstance(raw_id, str) or not RPC_REQUEST_ID_RE.fullmatch(raw_id):
        return error_frame(request_id=req_id, code=ipc_errors.INVALID_ARGUMENT, message="invalid requestId"), None
    keys = set(frame)
    if frame.get("type") != "stream-request" or not _STREAM_REQUIRED_KEYS.issubset(keys) or not keys.issubset(_STREAM_ALLOWED_KEYS):
        return error_frame(request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT, message="invalid stream request schema"), None
    rpc_name = frame.get("method")
    if not isinstance(rpc_name, str) or not rpc_name:
        return error_frame(request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT, message="invalid method name"), None
    if not _is_restore_done(app):
        return error_frame(
            request_id=raw_id, code=ipc_errors.DAEMON_RESTORING,
            message="daemon restore is in progress", method=rpc_name,
        ), None
    owner_uid = _serving_owner_uid(app)
    if owner_uid is None or owner_uid != session.owner_uid:
        return error_frame(
            request_id=raw_id, code=ipc_errors.CALLER_NOT_AUTHORIZED,
            message="serving owner unavailable", method=rpc_name, data={"reason": "owner-changed"},
        ), None
    expected_host = resolve_expected_target_host(app, owner_uid, resolver=expected_target_host_resolver)
    if expected_host is None or expected_host != session.target_host:
        return error_frame(
            request_id=raw_id, code=ipc_errors.TARGET_NOT_FOUND,
            message="targetHost mismatch", method=rpc_name, data={"reason": "target-mismatch"},
        ), None
    try:
        binding = _store(app).authenticate_bearer(
            bearer=session.bearer, tunnel_public=session.peer_public,
            current_owner_uid=owner_uid, expected_target_host=expected_host,
        )
    except (MobileAccessError, DaemonRequestError) as error:
        return error_frame(request_id=raw_id, code=error.code, message=str(error), method=rpc_name, data=error.data), None
    if binding.binding_id != session.binding_id or (session.generation > 0 and binding.generation != session.generation):
        return error_frame(
            request_id=raw_id, code=ipc_errors.CALLER_NOT_AUTHORIZED,
            message="binding generation changed", method=rpc_name, data={"reason": "binding-revoked"},
        ), None
    if CAPABILITY_SERVER_STREAM not in session.capabilities:
        return error_frame(
            request_id=raw_id, code=ipc_errors.METHOD_NOT_FOUND,
            message="server-stream capability not negotiated", method=rpc_name,
        ), None
    if CAPABILITY_METHOD_METADATA in session.capabilities:
        return _validate_paired_stream(app, frame, raw_id, rpc_name)
    if rpc_name in LEGACY_MOBILE_WHITELIST_SET:
        return error_frame(
            request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT,
            message="method does not support server-stream", method=rpc_name,
        ), None
    if rpc_name not in LEGACY_MOBILE_STREAM_WHITELIST_SET:
        return error_frame(request_id=raw_id, code=ipc_errors.METHOD_NOT_FOUND, message="unknown method", method=rpc_name), None
    params = frame.get("params")
    if not isinstance(params, dict):
        return error_frame(request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT, message="params must be an object", method=rpc_name), None
    try:
        params_size = len(canonical_json_bytes(params))
    except (TypeError, ValueError):
        return error_frame(request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT, message="params are not valid JSON", method=rpc_name), None
    if params_size > MAX_REQUEST_PARAMS_BYTES:
        return error_frame(request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT, message="params exceed size limit", method=rpc_name), None
    for forbidden in sorted(FORBIDDEN_IDENTITY_FIELDS):
        if forbidden in params:
            return error_frame(
                request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT,
                message="identity field is not allowed in mobile params",
                method=rpc_name, data={"field": forbidden},
            ), None
    if "revision" in frame and not isinstance(frame["revision"], str):
        return error_frame(
            request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT,
            message="revision must be a string", method=rpc_name, data={"field": "revision"},
        ), None
    active_registry = registry or _default_registry()
    bound = active_registry.get(rpc_name)
    if bound is None or bound.spec.mode != "server-stream" or bound.spec.mutates:
        return error_frame(request_id=raw_id, code=ipc_errors.METHOD_NOT_FOUND, message="unknown stream method", method=rpc_name), None
    spec = bound.spec
    params_schema, _, expected_rev = _method_projection(spec)
    if "revision" in frame and frame["revision"] != expected_rev:
        return error_frame(
            request_id=raw_id, code=ipc_errors.VERSION_MISMATCH,
            message="method revision mismatch", method=rpc_name,
        ), None
    if next(_validator_for(("params", expected_rev), params_schema).iter_errors(params), None) is not None:
        return error_frame(request_id=raw_id, code=ipc_errors.INVALID_ARGUMENT, message="params do not match mobile schema", method=rpc_name), None
    owner = app.owner
    if not isinstance(owner, str) or not owner.strip():
        return error_frame(
            request_id=raw_id, code=ipc_errors.CALLER_NOT_AUTHORIZED,
            message="serving owner unavailable", method=rpc_name, data={"reason": "owner-changed"},
        ), None
    owner_uri = canonical_user_uri(owner)
    invoke_params = dict(params)
    invoke_params["from"] = owner_uri
    shape = _StreamShape(spec.result_schema, frozenset(item.code for item in spec.errors), expected_rev)
    return None, (raw_id, rpc_name, invoke_params, shape, owner_uri)


def _validate_paired_stream(
    app: MobilePort, frame: Mapping[str, Any], request_id: str, name: str,
) -> tuple[dict[str, Any] | None, tuple[str, str, dict[str, Any], _StreamShape, str] | None]:
    """The page's rules for a stream; the envelope and the pairing are already verified."""

    page, owner = paired_page(app), app.owner
    params, revision = frame["params"], frame.get("revision")
    code, message, data = ipc_errors.INVALID_ARGUMENT, "", None
    if page is None or not isinstance(owner, str) or not owner.strip():
        code, message, data = (
            ipc_errors.CALLER_NOT_AUTHORIZED, "serving owner unavailable", {"reason": "owner-changed"})
    elif "revision" in frame and not isinstance(revision, str):
        message, data = "revision must be a string", {"field": "revision"}
    else:
        try:
            bound, method, expected = bind_paired_stream(page, name, params, revision)
        except DaemonRequestError as error:
            code, message, data = error.code, str(error), error.data
        else:
            codes = frozenset(str(item.get("code")) for item in method.errors)
            shape = _StreamShape(method.result_schema, codes, expected)
            return None, (request_id, name, bound, shape, canonical_user_uri(owner))
    return error_frame(request_id=request_id, code=code, message=message, method=name, data=data), None


def serve_stream_request(
    app: MobilePort,
    session: HelloSession,
    frame: Mapping[str, Any],
    *,
    stream: Any,
    stop_event: threading.Event | None = None,
    registry: MethodRegistry | None = None,
    expected_target_host_resolver: TargetHostResolver | None = None,
    cancelled: Callable[[], bool] | None = None,
    write_timeout: float = DEFAULT_STREAM_WRITE_TIMEOUT_SECONDS,
    max_duration: float = MAX_STREAM_DURATION_SECONDS,
    max_per_binding_streams: int = MAX_MOBILE_SSE_STREAMS_PER_BINDING,
    max_total_streams: int = MAX_MOBILE_SSE_STREAMS_TOTAL,
) -> bool:
    """Admit one mobile server-stream request, confirm open, and pump raw SSE bytes until closed."""

    from ..admission import (
        INVALID_RESPONSE,
        _is_restore_done,
        _map_invoke_error,
        _serving_owner_uid,
        _to_plain_json,
        _validator_for,
        resolve_expected_target_host,
    )

    err, validated = _validate_stream_request(
        app,
        session,
        frame,
        registry=registry,
        expected_target_host_resolver=expected_target_host_resolver,
    )
    if err is not None or validated is None:
        return _write_stream_error(
            stream,
            err or error_frame(request_id="", code=ipc_errors.INVALID_ARGUMENT, message="invalid stream request"),
        )

    raw_id, rpc_name, invoke_params, shape, owner_uri = validated
    open_subscription = app.open_subscription
    page = paired_page(app) if CAPABILITY_METHOD_METADATA in session.capabilities else None
    if page is not None and open_subscription is not None:
        open_subscription = page.open_paired_stream
    if open_subscription is None:
        return _write_stream_error(
            stream,
            error_frame(
                request_id=raw_id, code=ipc_errors.DAEMON_NOT_READY,
                message="daemon subscription is not ready", method=rpc_name,
            ),
        )

    result_schema = _to_plain_json(shape.result_schema)
    result_validator = _validator_for(("result", shape.revision), result_schema)
    requested_conversation_id = invoke_params.get("conversationId")
    deadline = time.monotonic() + max(0.1, max_duration)

    def _authorize() -> bool:
        if stop_event is not None and stop_event.is_set():
            return False
        if not _is_restore_done(app):
            return False
        current_owner_uid = _serving_owner_uid(app)
        if current_owner_uid is None or current_owner_uid != session.owner_uid:
            return False
        current_owner = app.owner
        if not isinstance(current_owner, str) or not current_owner.strip() or canonical_user_uri(current_owner) != owner_uri:
            return False
        current_host = resolve_expected_target_host(app, current_owner_uid, resolver=expected_target_host_resolver)
        if current_host is None or current_host != session.target_host:
            return False
        try:
            binding = _store(app).authenticate_bearer(
                bearer=session.bearer,
                tunnel_public=session.peer_public,
                current_owner_uid=current_owner_uid,
                expected_target_host=current_host,
            )
        except (MobileAccessError, DaemonRequestError):
            return False
        if binding.binding_id != session.binding_id:
            return False
        if session.generation > 0 and binding.generation != session.generation:
            return False
        return True

    def _is_cancelled() -> bool:
        if stop_event is not None and stop_event.is_set():
            return True
        if cancelled is not None and cancelled():
            return True
        if time.monotonic() >= deadline:
            return True
        if _peer_closed_or_sent_data(stream):
            return True
        return not _authorize()

    quota = _quota_for_app(app)
    if not quota.try_reserve(
        session.binding_id,
        max_per_binding=max_per_binding_streams,
        max_total=max_total_streams,
    ):
        return _write_stream_error(
            stream,
            error_frame(
                request_id=raw_id, code=ipc_errors.DAEMON_UNAVAILABLE,
                message="mobile stream capacity reached", method=rpc_name,
            ),
        )
    opened = False
    try:
        with open_subscription(invoke_params, authorize=_authorize) as subscription:
            first_item = subscription.next_frame(_is_cancelled)
            if not isinstance(first_item, Mapping) or "result" not in first_item:
                return _write_stream_error(
                    stream,
                    error_frame(
                        request_id=raw_id, code=INVALID_RESPONSE,
                        message="daemon returned an invalid initial subscription frame",
                        method=rpc_name, dispatch="unknown",
                    ),
                )
            first_sse = _encode_sse_event(
                first_item["result"],
                validator=result_validator,
                expected_seq=1,
                requested_conversation_id=requested_conversation_id,
            )
            if first_sse is None:
                return _write_stream_error(
                    stream,
                    error_frame(
                        request_id=raw_id, code=INVALID_RESPONSE,
                        message="daemon returned an invalid initial subscription frame",
                        method=rpc_name, dispatch="unknown",
                    ),
                )
            if _is_cancelled():
                return False
            settimeout = getattr(stream, "settimeout", None)
            if callable(settimeout):
                settimeout(write_timeout)
            write_frame(
                stream,
                {
                    "wire": WIRE_PROTOCOL,
                    "type": "stream-open",
                    "requestId": raw_id,
                    "ok": True,
                    "method": rpc_name,
                    "dispatch": "dispatched",
                    "mediaType": "text/event-stream",
                },
            )
            opened = True
            stream.sendall(first_sse)
            expected_seq = 2
            while not _is_cancelled():
                item = subscription.next_frame(_is_cancelled)
                if item is None or _is_cancelled():
                    break
                if not isinstance(item, Mapping):
                    break
                if item.get("heartbeat") is True and len(item) == 1:
                    stream.sendall(_SSE_HEARTBEAT_BYTES)
                    continue
                if "result" not in item:
                    break
                event = item["result"]
                encoded = _encode_sse_event(
                    event,
                    validator=result_validator,
                    expected_seq=expected_seq,
                    requested_conversation_id=requested_conversation_id,
                )
                if encoded is None:
                    break
                stream.sendall(encoded)
                expected_seq += 1
                event_type = event.get("type")
                if event_type == "catalog" or (event_type == "reset" and event.get("reason") == "expiry"):
                    break
    except (TimeoutError, OSError):
        return opened
    except Exception as error:
        if not opened:
            mapped, _close = _map_invoke_error(
                error, request_id=raw_id, method=rpc_name, declared_codes=shape.declared_codes
            )
            return _write_stream_error(stream, mapped)
    finally:
        quota.release(session.binding_id)
    return opened
