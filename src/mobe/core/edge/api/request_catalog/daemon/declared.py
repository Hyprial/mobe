"""Methods declared ahead of their implementation (GUI rework, contract slice C).

Decision notes (GUI rework C-methods, confirmed 2026-12-08):

- A declared-only method has a full ``MethodSpec`` and a full example set,
  and is bound to a ``DeclaredOnly`` handler.  The binding is the only
  record: ``daemon.catalog`` reports every method bound this way as
  ``unsupported`` with the reason ``DECLARED_ONLY``, and implementing a
  method means binding its real handler.  There is no second list to keep
  in step.
- ``unsupported`` and not ``not-ready``: the HTTP entry builds no route for
  an unsupported method and its ``/ready`` does not wait for one, while a
  ``not-ready`` method would hold ``/ready`` false for ever.  The GUI session
  catalog therefore omits the method, a GUI call is refused before dispatch
  with ``METHOD_NOT_FOUND``, and the Contract Mock still replays the
  declared examples.
- An IPC caller reaches the handler, which refuses with
  ``NOT_IMPLEMENTED_ERROR``.  Until the owner approves a code of its own
  this reuses ``METHOD_NOT_FOUND``, the code an HTTP caller meets for the
  same method, with ``data.reason`` ``DECLARED_ONLY`` so a caller can tell
  it from an unknown name.  ``UNSUPPORTED`` (the retired ``agent.task`` v1
  shell) and ``UNSUPPORTED_CAPABILITY`` (harness params) already mean
  something else.
- Domain codes the declarations name (``RECAP_*``, ``FEED_*``, upload and
  avatar codes) are only declared here.  Each joins the error registry in
  the commit that first raises it, so the frozen registry never holds a
  code no daemon sends.
- Writes declare ``retry="never"``: a creation takes an ``idempotencyKey``
  and a replay answers the first call with ``replayed: true``; a set to a
  target value takes no key and the caller re-reads after an unknown
  result.  Reads declare ``retry="safe"``.  These are the two profiles the
  HTTP entry admits.
- Times are integer milliseconds named ``…AtMs``.  A page is ``cursor`` and
  ``limit`` (1-100) in, ``nextCursor`` (null on the last page) out.

Decision notes (slice #1550, 2026-12-21): ``OUTCOME_UNKNOWN_ERROR`` is the
answer when a document write can be proved neither saved nor absent.  It is
declared by every method that writes a conversation document, because an
undeclared handler code reaches the caller as ``DAEMON_ERROR``.  It is no
permit to send again: ``commitState`` is ``unknown``, or ``saved`` when the
write is on disk and only its follow-up work was cut short.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from mobe.kernel import (
    DaemonRequestError,
    HttpBinding,
    IdempotencySpec,
    IdentityBinding,
    MethodError,
    MethodExample,
    MethodExampleError,
    MethodSpec,
    ipc_errors,
)

JsonObject = dict[str, Any]

DECLARED_ONLY_REASON = "DECLARED_ONLY"
PAGE_MAX = 100

STRING: JsonObject = {"type": "string", "minLength": 1}
NULLABLE_STRING: JsonObject = {"type": ["string", "null"], "minLength": 1}
AT_MS: JsonObject = {"type": "integer", "minimum": 0}
COUNT: JsonObject = {"type": "integer", "minimum": 0}
REVISION: JsonObject = {"type": "integer", "minimum": 0}
CURSOR: JsonObject = {**STRING, "description": "The nextCursor of the previous page."}
LIMIT: JsonObject = {"type": "integer", "minimum": 1, "maximum": PAGE_MAX}
NEXT_CURSOR: JsonObject = {
    "type": ["string", "null"],
    "minLength": 1,
    "description": "Pass as cursor for the next page; null on the last page.",
}
IDEMPOTENCY_KEY: JsonObject = {
    "type": "string",
    "minLength": 22,
    "maxLength": 128,
    "pattern": r"^[A-Za-z0-9_-]+$",
    "description": "Makes a retry of this call answer the first call.",
}
OPERATION_ID: JsonObject = {**STRING, "description": "The idempotencyKey of the call."}
REPLAYED: JsonObject = {
    "type": "boolean",
    "description": "True when this answer replays the first call with the same idempotencyKey.",
}
SUBJECT: JsonObject = {
    "type": "string",
    "pattern": r"^(user:[^\s:]+|a\.[a-z2-7]{26}|g\.[a-z2-7]{26})$",
    "description": "A person (user:<owner>), an agent (a.<id>) or a group (g.<id>).",
}
PARTY: JsonObject = {
    "type": "object",
    "properties": {
        "id": SUBJECT,
        "kind": {"enum": ["user", "agent"]},
        "displayName": STRING,
    },
    "required": ["id", "kind", "displayName"],
    "additionalProperties": False,
}

NO_IDENTITY_HTTP = HttpBinding(IdentityBinding("none"))


def text(max_length: int, description: str | None = None) -> JsonObject:
    schema: JsonObject = {"type": "string", "minLength": 1, "maxLength": max_length}
    if description:
        schema["description"] = description
    return schema


def obj(*optional: str, **properties: Any) -> JsonObject:
    """A closed object; every property is required except those named in *optional*."""

    return {
        "type": "object",
        "properties": properties,
        "required": sorted(name for name in properties if name not in optional),
        "additionalProperties": False,
    }


def nullable(schema: Mapping[str, Any]) -> JsonObject:
    return {"oneOf": [dict(schema), {"type": "null"}]}


def page(item_key: str, item: Mapping[str, Any], **extra: Any) -> JsonObject:
    return obj(**{item_key: {"type": "array", "items": dict(item)}}, nextCursor=NEXT_CURSOR, **extra)


NOT_IMPLEMENTED_ERROR = MethodError(
    ipc_errors.METHOD_NOT_FOUND,
    obj(method=STRING, reason={"const": DECLARED_ONLY_REASON}),
    description="the method is declared but this daemon does not implement it yet",
)
INVALID_ERROR = MethodError(
    ipc_errors.INVALID_ARGUMENT,
    obj(
        "field", "reason", "unexpectedFields", "maxLength", "maxBytes",
        field=STRING,
        reason=STRING,
        unexpectedFields={"type": "array", "items": STRING},
        maxLength={"type": "integer", "minimum": 1},
        maxBytes={"type": "integer", "minimum": 1},
    ),
    description="params rejected",
)
UNAVAILABLE_ERROR = MethodError(
    ipc_errors.DAEMON_UNAVAILABLE,
    description="the stored state cannot be read or written now; retry the same call",
)

COMMIT_STATE: JsonObject = {
    "enum": ["unknown", "saved"],
    "description": "saved: the write is stored and only its follow-up work was cut short.",
}
OUTCOME_UNKNOWN_ERROR = MethodError(
    ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
    obj(commitState=COMMIT_STATE),
    description="the write may or may not be saved; inspect the affected state before writing again",
)


def outcome_unknown_error(description: str) -> MethodError:
    return MethodError(
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
        obj(commitState=COMMIT_STATE),
        description=description,
    )


def domain_error(code: str, description: str, **data: Any) -> MethodError:
    return MethodError(code, obj(**data) if data else None, description=description)


def declared_spec(
    name: str,
    owner: str,
    params: JsonObject,
    result: JsonObject,
    errors: tuple[MethodError, ...],
    *,
    mutates: bool,
    scope: str,
    audience: tuple[str, ...] = ("local-operator",),
    http: HttpBinding = NO_IDENTITY_HTTP,
    echo_key: bool = False,
) -> MethodSpec:
    """One declared-only method: the HTTP write or read profile plus the refusal."""

    return MethodSpec(
        name=name,
        owner=owner,
        params_schema=params,
        result_schema=result,
        errors=(*errors, NOT_IMPLEMENTED_ERROR),
        mode="unary",
        mutates=mutates,
        retry="never" if mutates else "safe",
        audience=audience,
        http_exposed=True,
        http_binding=http,
        confirmation="none",
        idempotency=IdempotencySpec(mode="never" if mutates else "safe", scope=scope),
        mock_echo={"idempotencyKey": "operationId"} if echo_key else None,
    )


@dataclass(frozen=True, slots=True)
class DeclaredOnly:
    """The handler of a declared-only method: always the not-implemented refusal."""

    method: str

    def __call__(
        self, app: Any, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
    ) -> JsonObject:
        raise DaemonRequestError(
            NOT_IMPLEMENTED_ERROR.code,
            f"{self.method} is declared but not implemented by this daemon",
            data={"method": self.method, "reason": DECLARED_ONLY_REASON},
        )


def declared_bindings(*specs: MethodSpec) -> tuple[tuple[MethodSpec, DeclaredOnly], ...]:
    return tuple((spec, DeclaredOnly(spec.name)) for spec in specs)


@functools.lru_cache(maxsize=1)
def declared_only_names() -> frozenset[str]:
    """The registry's methods whose handler is the not-implemented refusal."""

    from ..registry import METHOD_REGISTRY

    return frozenset(
        name
        for name in METHOD_REGISTRY.names
        if isinstance(METHOD_REGISTRY.get(name).handler, DeclaredOnly)  # type: ignore[union-attr]
    )


def example_id(prefix: str, stem: str) -> str:
    """A placeholder id of the base32 shape: *stem* padded with ``a`` to 26 characters."""

    return f"{prefix}.{stem.ljust(26, 'a')}"


def invalid_case(name: str, description: str, params: Any, message: str) -> MethodExample:
    return MethodExample(
        name=name,
        kind="invalid-params",
        description=description,
        params=params,
        error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, message),
    )


def success(name: str, description: str, params: Any, result: Any) -> MethodExample:
    return MethodExample(name=name, kind="success", description=description, params=params, result=result)


def empty(name: str, description: str, params: Any, result: Any, reason: str) -> MethodExample:
    return MethodExample(
        name=name, kind="empty", description=description, params=params, result=result, reason=reason,
    )


def refused(
    name: str, description: str, params: Any, code: str, message: str, data: Any = None,
) -> MethodExample:
    return MethodExample(
        name=name,
        kind="domain-error",
        description=description,
        params=params,
        error=MethodExampleError(code, message, data),
    )


__all__ = [
    "AT_MS",
    "COMMIT_STATE",
    "COUNT",
    "CURSOR",
    "DECLARED_ONLY_REASON",
    "DeclaredOnly",
    "IDEMPOTENCY_KEY",
    "INVALID_ERROR",
    "LIMIT",
    "NOT_IMPLEMENTED_ERROR",
    "OPERATION_ID",
    "OUTCOME_UNKNOWN_ERROR",
    "PARTY",
    "REPLAYED",
    "REVISION",
    "STRING",
    "SUBJECT",
    "UNAVAILABLE_ERROR",
    "declared_bindings",
    "declared_only_names",
    "declared_spec",
    "domain_error",
    "empty",
    "example_id",
    "invalid_case",
    "nullable",
    "obj",
    "page",
    "refused",
    "success",
    "text",
]
