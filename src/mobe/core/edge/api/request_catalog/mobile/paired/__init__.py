"""A phone that negotiated ``method-metadata-v1``: the page's methods over the phone's wire.

Decision (owner 2026-12-23, #2429): a paired phone is its user.  It may call what the page may
call, under the page's rules, so nothing here names a method or adds a rule about one.  The
hello and every call read the same table, ``PairedPageMixin.paired_page_methods``.  The
listener verified the pairing right before each function here that serves a request.

This module adds only what belongs to the wire: the published entry and its digest, the write
envelope, and ``dispatch``.  ``dispatch`` follows whether the method started, never the error
code alone, because a phone forgets a write that is answered ``not-dispatched``.

The digest is computed over canonical JSON, which has no integer beyond 2**53-1 on the phone.
A bound beyond it is left out of the published schema and still checked here (2026-12-24).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from math import ceil
from typing import TYPE_CHECKING, Any

from mobe.kernel import DaemonRequestError, PageAccessError, PageMethod, ipc_errors

from ....ipc.page import (
    UNDECLARED_CALL_SECONDS,
    PairedCallExpired,
    PairedPageMixin,
    PairedPeerGone,
    bind_page_params,
)
from ..codec import canonical_json_bytes
from ..wire import (
    MAX_REQUEST_PARAMS_BYTES,
    MAX_RESPONSE_RESULT_BYTES,
    OPERATION_KEY_RE,
    WIRE_PROTOCOL,
    compute_catalog_digest,
    compute_method_revision,
    error_frame,
)

if TYPE_CHECKING:
    from ....ports import MobilePort
    from ..admission import HelloSession

CAPABILITY_METHOD_METADATA = "method-metadata-v1"
INVALID_RESPONSE = "INVALID_RESPONSE"
MAX_CANONICAL_INTEGER = 2**53 - 1
_BOUNDS = frozenset({"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"})
_UNSETTLED_WRITE = frozenset({ipc_errors.DAEMON_ERROR, ipc_errors.SUBMIT_OUTCOME_UNKNOWN})

Reply = tuple[dict[str, Any], bool]


def paired_page(app: MobilePort) -> PairedPageMixin | None:
    """The page entry of a daemon that has one; without it the capability is not offered."""

    return app if isinstance(app, PairedPageMixin) else None


@contextmanager
def paired_session(app: MobilePort, session: HelloSession) -> Iterator[HelloSession]:
    """Give one connection its page session and end it with the connection."""

    page = paired_page(app)
    if page is None or CAPABILITY_METHOD_METADATA not in session.capabilities:
        yield session
        return
    opened = page.open_paired_page(session.binding_id)
    try:
        yield replace(session, page=opened)
    finally:
        page.close_paired_page(opened)


def published_schema(value: Any) -> Any:
    """Plain JSON of a schema without the bounds canonical JSON cannot hold."""

    if isinstance(value, Mapping):
        return {
            str(key): published_schema(item) for key, item in value.items()
            if not (key in _BOUNDS and type(item) is int and abs(item) > MAX_CANONICAL_INTEGER)
        }
    if isinstance(value, (list, tuple)):
        return [published_schema(item) for item in value]
    return value


def published_entry(method: PageMethod, *, ready: bool) -> dict[str, Any]:
    """One method of the hello; ``revision`` covers everything but readiness and the time limit.

    The time limit is always sent: without one the phone waits 15 seconds, not as long as here.
    """

    params_schema, result_schema = published_schema(method.params_schema), published_schema(method.result_schema)
    confirmation: dict[str, Any] = {"confirmation": method.confirmation}
    if method.preview is not None:
        confirmation["preview"] = published_schema(method.preview)
    if method.preview_of is not None:
        confirmation["previewOf"] = method.preview_of
    return {
        "name": method.name,
        "callable": ready,
        "state": "available" if ready else "not-ready",
        "mutates": method.mutates,
        "revision": compute_method_revision(
            method.name, method.mutates, params_schema, result_schema, mode=method.mode, confirmation=confirmation),
        "paramsSchema": params_schema,
        "resultSchema": result_schema,
        **({"mode": method.mode} if method.mode != "unary" else {}),
        **confirmation,
        "timeoutSeconds": ceil(method.deadline(UNDECLARED_CALL_SECONDS)),
    }


def build_paired_catalog(
    app: MobilePort, page: PairedPageMixin, *, streams: bool,
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """The digest, the methods and the verified writes of one hello."""

    entries = [
        published_entry(method, ready=method.ready and (method.mode == "unary" or app.open_subscription is not None))
        for _name, method in sorted(page.paired_page_methods().items())
        if streams or method.mode == "unary"
    ]
    writes = [entry["name"] for entry in entries if entry["mutates"] and entry["callable"]]
    return compute_catalog_digest(entries), entries, writes


def bind_paired_stream(
    page: PairedPageMixin, name: str, params: Any, revision: str | None,
) -> tuple[dict[str, Any], PageMethod, str]:
    """The checked parameters of a stream, its method and its revision; raises a refusal."""

    method = page.paired_page_methods().get(name)
    if method is None:
        raise DaemonRequestError(ipc_errors.METHOD_NOT_FOUND, "unknown method")
    if method.mode != "server-stream":
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "method does not support server-stream")
    problem = _params_problem(params)
    if problem is not None:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, problem)
    expected = _revision(method)
    if revision is not None and revision != expected:
        raise DaemonRequestError(ipc_errors.VERSION_MISMATCH, "method revision mismatch")
    return bind_page_params(method, params, owner=page.owner or None, actor=None), method, expected


def handle_paired_call(
    page: PairedPageMixin, session: HelloSession, frame: Mapping[str, Any], *,
    streams: bool, peer_gone: Callable[[], bool] | None,
) -> Reply:
    """Run one request frame whose envelope and pairing were just verified."""

    request_id, name, params = frame["requestId"], frame["method"], frame["params"]
    methods = page.paired_page_methods()
    method = methods.get(name)
    if method is None or (method.mode != "unary" and not streams):
        return _refused(request_id, name, ipc_errors.METHOD_NOT_FOUND, "unknown method")
    if method.mode != "unary":
        return _refused(
            request_id, name, ipc_errors.INVALID_ARGUMENT, "streaming method requires a dedicated stream request")
    problem = _params_problem(params)
    if problem is not None or session.page is None:
        return _refused(request_id, name, ipc_errors.INVALID_ARGUMENT, problem or "this connection has no page session")
    refusal = _envelope_refusal(method, frame, params)
    if refusal is not None:
        code, message, data = refusal
        return _refused(request_id, name, code, message, data)

    started: list[bool] = []
    try:
        result = page.run_paired_page(
            method, params, session=session.page, methods=methods,
            entered=lambda: started.append(True), peer_gone=peer_gone,
        )
    except PairedPeerGone:
        raise
    except Exception as error:  # noqa: BLE001 - every failure needs an honest dispatch
        return _failure(request_id, method, error, started=bool(started))
    try:
        fits = len(canonical_json_bytes(result)) <= MAX_RESPONSE_RESULT_BYTES
    except (TypeError, ValueError):
        fits = False
    if not fits:
        return _answer(request_id, name, INVALID_RESPONSE, "daemon returned an invalid response", "unknown")
    return {
        "wire": WIRE_PROTOCOL, "type": "response", "requestId": request_id, "ok": True,
        "method": name, "dispatch": "dispatched", "result": result,
    }, False


def _revision(method: PageMethod) -> str:
    return published_entry(method, ready=method.ready)["revision"]


def _params_problem(params: Any) -> str | None:
    if not isinstance(params, dict):
        return "params must be an object"
    try:
        size = len(canonical_json_bytes(params))
    except (TypeError, ValueError):
        return "params are not valid JSON"
    return "params exceed size limit" if size > MAX_REQUEST_PARAMS_BYTES else None


def _envelope_refusal(
    method: PageMethod, frame: Mapping[str, Any], params: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]] | None:
    """A write names the revision it was made for and its own key; a read has no key."""

    revision, key = frame.get("revision"), frame.get("operationKey")
    if not (isinstance(revision, str) and revision) and (method.mutates or "revision" in frame):
        return ipc_errors.INVALID_ARGUMENT, "a valid revision is required", {"field": "revision"}
    if method.mutates:
        if not isinstance(key, str) or not OPERATION_KEY_RE.fullmatch(key):
            return ipc_errors.INVALID_ARGUMENT, "valid operationKey is required for mutating methods", {
                "field": "operationKey"}
        if "idempotencyKey" in method.params_schema.get("properties", {}) and params.get("idempotencyKey") != key:
            return ipc_errors.INVALID_ARGUMENT, "operationKey must match params.idempotencyKey", {
                "field": "operationKey"}
    elif "operationKey" in frame:
        return ipc_errors.INVALID_ARGUMENT, "operationKey is only allowed for mutating methods", {
            "field": "operationKey"}
    expected = _revision(method) if revision is not None else None
    if revision != expected:
        return ipc_errors.VERSION_MISMATCH, "method revision mismatch", {
            "method": method.name, "expected": expected, "received": revision}
    return None


def _failure(request_id: str, method: PageMethod, error: Exception, *, started: bool) -> Reply:
    """What the phone may conclude: nothing ran, the method refused, or nobody knows."""

    name, cause = method.name, error.__cause__
    if isinstance(error, PairedCallExpired):
        return _answer(request_id, name, ipc_errors.IPC_TIMEOUT, "request timed out", "unknown")
    refusal = error if isinstance(error, DaemonRequestError) else DaemonRequestError(
        ipc_errors.DAEMON_ERROR, "daemon request failed")
    if not started:
        return _answer(request_id, name, refusal.code, str(refusal), "not-dispatched", refusal.data)
    if isinstance(cause, ipc_errors.DaemonRestoringError):
        return _answer(
            request_id, name, ipc_errors.DAEMON_RESTORING, "daemon restore is in progress", "not-dispatched")
    if isinstance(cause, PageAccessError):
        return _answer(request_id, name, INVALID_RESPONSE, "daemon returned an invalid response", "unknown")
    if isinstance(cause, ipc_errors.TransientDaemonError):
        return _answer(
            request_id, name, cause.code, "daemon temporarily unavailable", "unknown", refusal.data)
    if isinstance(cause, TimeoutError):
        return _answer(request_id, name, ipc_errors.IPC_TIMEOUT, "request timed out", "unknown")
    declared = any(item.get("code") == refusal.code for item in method.errors)
    settled = cause is not None and declared and not (method.mutates and refusal.code in _UNSETTLED_WRITE)
    return _answer(
        request_id, name, refusal.code, str(refusal), "dispatched" if settled else "unknown", refusal.data)


def _refused(request_id: str, name: str, code: str, message: str, data: Any = None) -> Reply:
    return _answer(request_id, name, code, message, "not-dispatched", data)


def _answer(request_id: str, name: str, code: str, message: str, dispatch: str, data: Any = None) -> Reply:
    """An error answer; the page's rules already reduced ``data`` to what the method declares."""

    answer = error_frame(request_id=request_id, code=code, message=message, dispatch=dispatch, method=name)
    return {**answer, "data": data}, dispatch == "unknown"


__all__ = [
    "CAPABILITY_METHOD_METADATA", "bind_paired_stream", "build_paired_catalog", "handle_paired_call",
    "paired_page", "paired_session", "published_entry", "published_schema",
]
