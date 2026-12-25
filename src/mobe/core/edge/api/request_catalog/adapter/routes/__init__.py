"""Configured outbound routes and observed candidates, with optional write expectations.

``expectedRevision`` on add/remove is optional (F1a, 2026-11-24): when sent, a
stale revision is refused with ``ADAPTER_CONFIG_CONFLICT``; when omitted, the
write still refuses a taken, unbound or default route under the daemon's write
lease, so a one-request CLI write cannot silently retarget a route.

``adapter.routes.send`` (I4b, owner item Q0-d, 2026-11-24; extended in #2308
Step 2, 2026-12-24) posts text and/or authorized local files to a route named
by the adapter's own route name (optionally disambiguated by ``adapter``).  It
is not HTTP-exposed.  The legacy ``{route, message, sender}`` shape is removed;
callers authenticate via ``from`` (with ``sessionRef`` for an agent session, or
the local operator identity with optional ``onBehalfOf`` naming a registered
local agent).  Each post and each refusal of the platform is logged as
``adapter.routes.send`` with the adapter, route, sender and state (and
``larkCode`` on a platform refusal).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.ports import AdapterPort
from mobe.core.runtime.ports import FAILURE_KINDS
from mobe.kernel import HttpBinding, IdentityBinding, MethodError, MethodSpec, ipc_errors

from mobe.core.edge.api.request_catalog.message.send.specs import (
    ATTACHMENT_ERRORS,
    SENDER_AUTH_ERRORS,
)

_STRING = {"type": "string", "minLength": 1}
_REVISION = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
_NAMES_STATUS = {"enum": ["complete", "partial", "unavailable"]}
_ROUTE = {"type": "object", "properties": {
    "name": _STRING, "type": {"enum": ["direct", "fanout"]}, "nativeId": _STRING,
    "members": {"type": "array", "items": _STRING}, "nickname": _STRING,
    "chatName": {"type": ["string", "null"]},
}, "required": ["name", "type"], "additionalProperties": False}
_ADAPTER = {"type": "object", "properties": {
    "name": _STRING, "provider": {"const": "lark"}, "appId": _STRING,
    "routes": {"type": "array", "items": _ROUTE}, "defaultRoute": {"type": ["string", "null"]}, "revision": _REVISION,
    "namesStatus": _NAMES_STATUS,
}, "required": ["name", "provider", "appId", "routes", "defaultRoute", "revision"], "additionalProperties": False}
_RESULT = {"type": "object", "properties": {"ok": {"const": True}, "adapter": _ADAPTER},
           "required": ["ok", "adapter"], "additionalProperties": False}
_WRITE_RESULT = {**_RESULT, "properties": {**_RESULT["properties"], "configured": {"const": True},
                 "reloaded": {"type": "boolean"}, "nextAction": {"enum": ["none", "reload"]}},
                 "required": ["ok", "adapter", "configured", "reloaded", "nextAction"]}
_CANDIDATES = {"type": "object", "properties": {"ok": {"const": True}, "adapter": _STRING,
    "namesStatus": _NAMES_STATUS,
    "candidates": {"type": "array", "items": {"type": "object", "properties": {
        "chatId": _STRING, "chatType": {"type": ["string", "null"]}, "chatName": {"type": ["string", "null"]}}, "required": ["chatId", "chatType"], "additionalProperties": False}}},
    "required": ["ok", "adapter", "candidates"], "additionalProperties": False}


def _params(extra=None, optional=()):
    properties = {"name": _STRING, **(extra or {})}
    required = [key for key in properties if key not in optional]
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def _spec(action, params, result, *, write=False, audience=("local-operator",)):
    return MethodSpec(
        name="adapter.routes." + action, owner="daemon.adapters", params_schema=params, result_schema=result,
        errors=tuple(MethodError(code) for code in (ipc_errors.INVALID_ARGUMENT, ipc_errors.CALLER_NOT_AUTHORIZED, ipc_errors.DAEMON_NOT_READY, ipc_errors.ADAPTER_NOT_FOUND,
            ipc_errors.DAEMON_ERROR, "ADAPTER_CONFIG_CONFLICT", "ROUTE_EXISTS", "ROUTE_NOT_FOUND", "ROUTE_IN_USE", ipc_errors.SUBMIT_OUTCOME_UNKNOWN)),
        mode="unary", mutates=write, retry="never" if write else "safe", audience=audience,
        http_exposed=True, http_binding=HttpBinding(IdentityBinding("none"), readiness="lark-service"), confirmation="none",
    )


LIST = _spec("list", _params(), _RESULT, audience=("local-operator", "bound-agent"))
CANDIDATES = _spec("candidates", _params(), _CANDIDATES)
ADD = _spec("add", _params({"route": _STRING, "chatId": _STRING, "makeDefault": {"type": "boolean"}, "expectedRevision": _REVISION}, ("expectedRevision",)), _WRITE_RESULT, write=True)
REMOVE = _spec("remove", _params({"route": _STRING, "clearDefault": {"type": "boolean"}, "expectedRevision": _REVISION}, ("expectedRevision",)), _WRITE_RESULT, write=True)


_POSTS = {"type": "array", "items": {"type": "object", "properties": {
    "chatId": _STRING, "nativeMessageId": _STRING}, "required": ["chatId", "nativeMessageId"], "additionalProperties": False}}
_RESOURCE_ITEM = {"type": "object", "properties": {
    "path": {"type": "string"}, "kind": {"type": "string"}, "mediaType": {"type": "string"},
}, "additionalProperties": False}
_ITEM_RECEIPT = {"type": "object", "properties": {
    "route": _STRING, "chatId": _STRING, "kind": {"enum": ["text", "file", "image"]}, "index": {"type": "integer", "minimum": 0},
    "state": {"enum": ["confirmed", "not-sent", "unknown", "unattempted"]},
    "fileName": _STRING, "nativeMessageId": _STRING, "fileKey": _STRING, "imageKey": _STRING, "reason": _STRING,
}, "required": ["route", "chatId", "kind", "state"], "additionalProperties": False}
_ITEMS = {"type": "array", "items": _ITEM_RECEIPT}
_PARTIAL_DATA = {"type": "object", "properties": {
    "adapter": _STRING, "route": _STRING, "partial": {"type": "boolean"}, "posts": _POSTS, "items": _ITEMS,
}, "required": ["adapter", "route", "partial", "posts", "items"], "additionalProperties": False}
_OP_FAILED_DATA = {"type": "object", "properties": {
    "operation": _STRING, "kind": {"enum": list(FAILURE_KINDS)}, "reason": _STRING, "retryable": {"type": "boolean"},
    **_PARTIAL_DATA["properties"],
}, "required": ["operation", "kind", "reason", "retryable"], "additionalProperties": False}
SEND = MethodSpec(
    name="adapter.routes.send", owner="daemon.adapters",
    params_schema={"type": "object", "properties": {
        "route": _STRING, "adapter": _STRING, "message": _STRING,
        "from": _STRING, "sessionRef": _STRING, "onBehalfOf": _STRING,
        "resourcePaths": {"type": "array", "items": _RESOURCE_ITEM},
    }, "required": ["route", "from"], "additionalProperties": False},
    result_schema={"type": "object", "properties": {
        "ok": {"const": True}, "adapter": _STRING, "route": _STRING, "posts": _POSTS, "items": _ITEMS,
    }, "required": ["ok", "adapter", "route", "posts"], "additionalProperties": False},
    errors=(
        MethodError(ipc_errors.INVALID_ARGUMENT), MethodError("ROUTE_NOT_FOUND"),
        MethodError(ipc_errors.ADAPTER_NOT_FOUND), MethodError(ipc_errors.USER_DELIVERY_UNAVAILABLE),
        MethodError(ipc_errors.USER_DELIVERY_FAILED, _PARTIAL_DATA),
        MethodError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, _PARTIAL_DATA),
        MethodError(ipc_errors.ADAPTER_OPERATION_FAILED, _OP_FAILED_DATA),
        *SENDER_AUTH_ERRORS, *ATTACHMENT_ERRORS,
    ),
    mode="unary", mutates=True, retry="never", audience=("local-operator", "bound-agent"), confirmation="none",
)


def route_list(
    app: AdapterPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> Any:
    return app.adapter_routes(dict(params), action="list", trusted_message_origin=trusted_message_origin)


def candidates(
    app: AdapterPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> Any:
    return app.adapter_routes(dict(params), action="candidates", trusted_message_origin=trusted_message_origin)


def add(
    app: AdapterPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> Any:
    return app.adapter_routes(dict(params), action="add", trusted_message_origin=trusted_message_origin)


def remove(
    app: AdapterPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> Any:
    return app.adapter_routes(dict(params), action="remove", trusted_message_origin=trusted_message_origin)


def send(
    app: AdapterPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> Any:
    return app.adapter_routes_send(dict(params), trusted_message_origin=trusted_message_origin)


BINDINGS = ((LIST, route_list), (CANDIDATES, candidates), (ADD, add), (REMOVE, remove), (SEND, send))
