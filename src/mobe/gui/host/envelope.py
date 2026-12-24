# Host-generated refusals use the daemon HTTP envelope. Relayed responses
# retain their bytes and their upstream request IDs.
"""Host envelopes, header checks and bounded JSON body readers."""

from __future__ import annotations

import json
import uuid
from typing import Any, Literal, Mapping

from fastapi import Request, Response
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.types import Scope

from mobe.kernel import ipc_errors

Dispatch = Literal["not-dispatched", "dispatched", "unknown"]

MAX_REQUEST_BYTES = 131_072
MAX_SESSION_BYTES = 8_192
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

BASE_HEADERS = {
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
}


class HostFailure(Exception):
    """A refusal the host itself produces, with its dispatch truth."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        dispatch: Dispatch = "not-dispatched",
        method: str | None = None,
        data: Any = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.dispatch = dispatch
        self.method = method
        self.data = data

    def but(self, **changes: Any) -> "HostFailure":
        """A copy with some fields replaced (dispatch, method)."""
        fields: dict[str, Any] = {
            "status": self.status,
            "code": self.code,
            "message": self.message,
            "dispatch": self.dispatch,
            "method": self.method,
            "data": self.data,
        }
        fields.update(changes)
        status, code, message = fields.pop("status"), fields.pop("code"), fields.pop("message")
        return HostFailure(status, code, message, **fields)


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def loads_strict(raw: bytes) -> Any:
    """Parse UTF-8 JSON strictly; every failure, nesting depth included, is a ``ValueError``."""
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except RecursionError:
        raise ValueError("JSON is nested too deeply") from None
    except UnicodeDecodeError as error:
        raise ValueError("JSON is not UTF-8") from error


def header_safe(value: str) -> bool:
    """True when ``value`` can be sent as an HTTP header value: printable ASCII only."""
    return value.isascii() and value.isprintable()


def single_header(headers: Headers, name: str) -> str | None:
    """Return one non-empty value, treating repeated credentials as absent."""
    values = headers.getlist(name)
    return values[0] if len(values) == 1 and values[0] else None


def raw_target_path(scope: Scope) -> str:
    raw = scope.get("raw_path")
    return scope["path"] if raw is None else raw.decode("latin-1")


def raw_query(scope: Scope) -> str:
    return scope.get("query_string", b"").decode("latin-1")


def new_request_id() -> str:
    return f"gui-{uuid.uuid4()}"


def json_reply(status: int, payload: Any, headers: Mapping[str, str] | None = None) -> Response:
    return JSONResponse(payload, status_code=status, headers={**BASE_HEADERS, **(headers or {})})


def success_reply(
    request_id: str, fields: Mapping[str, Any], headers: Mapping[str, str] | None = None
) -> Response:
    payload = {"schemaVersion": 1, "ok": True, "requestId": request_id, **fields}
    return json_reply(200, payload, {"x-mobe-request-id": request_id, **(headers or {})})


def failure_reply(
    request_id: str, failure: HostFailure, headers: Mapping[str, str] | None = None
) -> Response:
    payload: dict[str, Any] = {
        "schemaVersion": 1,
        "ok": False,
        "requestId": request_id,
        "code": failure.code,
        "message": failure.message,
        "dispatch": failure.dispatch,
    }
    if failure.method is not None:
        payload["method"] = failure.method
    if failure.data is not None:
        payload["data"] = failure.data
    return json_reply(failure.status, payload, {"x-mobe-request-id": request_id, **(headers or {})})


def relay_reply(status: int, headers: Mapping[str, str], body: bytes) -> Response:
    return Response(body, status_code=status, headers=headers)


async def json_object(request: Request, limit: int, method: str | None = None) -> tuple[dict[str, Any], bytes]:
    """Read one bounded UTF-8 JSON object and return its original bytes for the relay."""
    media = single_header(request.headers, "content-type")
    if media is None or media.split(";", 1)[0].strip().lower() != "application/json":
        raise HostFailure(
            415, "HTTP_UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json", method=method
        )
    declared = single_header(request.headers, "content-length")
    if declared is not None and declared.isascii() and declared.isdecimal():
        digits = declared.lstrip("0") or "0"
        ceiling = str(limit)
        if (len(digits), digits) > (len(ceiling), ceiling):
            raise _too_large(method)
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise _too_large(method)
            body.extend(chunk)
    except ClientDisconnect:
        raise HostFailure(400, ipc_errors.INVALID_REQUEST, "request body was interrupted", method=method) from None
    raw = bytes(body)
    try:
        value = loads_strict(raw)
    except ValueError:
        raise HostFailure(400, ipc_errors.INVALID_REQUEST, "request body is not valid JSON", method=method) from None
    if not isinstance(value, dict):
        raise HostFailure(400, ipc_errors.INVALID_REQUEST, "request body must be a JSON object", method=method)
    return value, raw


def _too_large(method: str | None) -> HostFailure:
    return HostFailure(413, "HTTP_REQUEST_TOO_LARGE", "request body is too large", method=method)
