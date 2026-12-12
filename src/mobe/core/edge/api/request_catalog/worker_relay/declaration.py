# Decision record (B6d worker relay declaration, 2026-12-12):
# - Declares worker.channel.request as IPC-only, mutating, retry="never", and
#   ipc_param_validation="handler" so the existing producer, WorkerBinding,
#   bound_request allowlist, and session/epoch fence order stay untouched.
# - Requires the inner MethodSpec entries and the immutable allowlisted method
#   names from registry assembly; missing allowlisted declarations and recursive
#   relay allowlisting fail assembly loudly with MethodSpecError.
# - Reuses identical error data schemas verbatim and wraps distinct shapes for
#   one code in an object-root anyOf union (satisfying object_root=True and
#   Draft 2020-12 without additionalProperties: true). Fails loud if a multi-
#   shape union encounters local/external $ref or $defs/$definitions.
"""Declaration builder for the IPC-only worker.channel.request relay envelope."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from mobe.kernel import (
    IdempotencySpec,
    MethodError,
    MethodSpec,
    MethodSpecError,
    ipc_errors,
)

RELAY_METHOD = "worker.channel.request"

_JSON_VALUE: dict[str, Any] = {
    "type": ["string", "number", "boolean", "null", "array", "object"],
}
_OPEN_JSON_OBJECT: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": _JSON_VALUE,
}
_BINDING_STRING: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": 512,
}
_INNER_FRAME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "version": {"const": 1},
        "id": {"type": ["string", "null"], "minLength": 1, "maxLength": 256},
        "method": {"type": "string", "minLength": 1},
        "params": _OPEN_JSON_OBJECT,
    },
    "required": ["version", "method"],
    "additionalProperties": False,
}

PARAMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "actor": _BINDING_STRING,
        "sessionRef": _BINDING_STRING,
        "daemonEpoch": _BINDING_STRING,
        "request": _INNER_FRAME_SCHEMA,
    },
    "required": ["actor", "sessionRef", "daemonEpoch", "request"],
    "additionalProperties": False,
}

RESULT_SCHEMA: dict[str, Any] = _OPEN_JSON_OBJECT

OUTER_ERRORS: tuple[MethodError, ...] = (
    MethodError(
        ipc_errors.INVALID_ARGUMENT,
        description="Outer worker envelope, binding, or inner parameters were rejected.",
    ),
    MethodError(
        ipc_errors.INVALID_REQUEST,
        description="Inner worker IPC frame or request id was rejected.",
    ),
    MethodError(
        ipc_errors.METHOD_NOT_FOUND,
        description="Requested inner method is unavailable on the worker channel.",
    ),
    MethodError(
        ipc_errors.CALLER_NOT_AUTHORIZED,
        description="Inner actor or sessionRef did not match the bound worker channel.",
    ),
    MethodError(
        ipc_errors.STALE_SESSION,
        description="Worker channel binding expired or actor moved.",
    ),
    MethodError(
        ipc_errors.SESSION_SUPERSEDED,
        description="Worker session ref was retired or its agent was destroyed.",
    ),
    MethodError(
        ipc_errors.DAEMON_RESTORING,
        description="The IPC restore gate refused dispatch.",
    ),
    MethodError(
        ipc_errors.DAEMON_ERROR,
        description="Unhandled daemon failure or contract validation fold.",
    ),
)

_UNSUPPORTED_UNION_KEYWORDS = frozenset({"$ref", "$defs", "definitions"})


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(item) for item in value]
    return value


def _canonical_json(schema: Mapping[str, Any]) -> str:
    return json.dumps(schema, sort_keys=True, separators=(",", ":"))


def _contains_unsupported_union_keyword(value: Any) -> str | None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in _UNSUPPORTED_UNION_KEYWORDS:
                return str(key)
            found = _contains_unsupported_union_keyword(item)
            if found is not None:
                return found
    elif isinstance(value, (list, tuple)):
        for item in value:
            found = _contains_unsupported_union_keyword(item)
            if found is not None:
                return found
    return None


def _extract_spec(entry: Any) -> MethodSpec:
    if isinstance(entry, MethodSpec):
        return entry
    spec = getattr(entry, "spec", None)
    if isinstance(spec, MethodSpec):
        return spec
    if isinstance(entry, tuple) and entry and isinstance(entry[0], MethodSpec):
        return entry[0]
    raise TypeError(f"Expected MethodSpec or binding entry, got {type(entry).__name__}")


def _validate_allowed_methods(allowed_methods: Iterable[str]) -> tuple[str, ...]:
    names: set[str] = set()
    for method in allowed_methods:
        if not isinstance(method, str) or not method:
            raise MethodSpecError(
                f"{RELAY_METHOD}: allowlisted inner method names must be non-empty strings"
            )
        if method == RELAY_METHOD:
            raise MethodSpecError(
                f"{RELAY_METHOD}: recursive worker relay method cannot be allowlisted"
            )
        names.add(method)
    if not names:
        raise MethodSpecError(f"{RELAY_METHOD}: allowed_methods must not be empty")
    return tuple(sorted(names))


def _merge_error_declarations(
    error_sets: Iterable[Iterable[MethodError]],
) -> tuple[MethodError, ...]:
    descriptions: dict[str, str] = {}
    shapes: dict[str, list[dict[str, Any]]] = {}
    seen_shapes: dict[str, set[str]] = {}
    codes: set[str] = set()

    for errors in error_sets:
        for error in errors:
            code = error.code
            codes.add(code)
            if error.description and code not in descriptions:
                descriptions[code] = error.description
            if error.data_schema is None:
                continue
            plain = _thaw(error.data_schema)
            canonical = _canonical_json(plain)
            code_seen = seen_shapes.setdefault(code, set())
            if canonical not in code_seen:
                code_seen.add(canonical)
                shapes.setdefault(code, []).append(plain)

    merged: list[MethodError] = []
    for code in sorted(codes):
        distinct = shapes.get(code, [])
        description = descriptions.get(code, "")
        if not distinct:
            merged.append(MethodError(code, description=description))
        elif len(distinct) == 1:
            merged.append(MethodError(code, distinct[0], description=description))
        else:
            for candidate in distinct:
                unsupported = _contains_unsupported_union_keyword(candidate)
                if unsupported is not None:
                    raise MethodSpecError(
                        f"{RELAY_METHOD}.errors[{code}]: cannot build union data_schema "
                        f"containing unsupported keyword {unsupported!r}"
                    )
            union_schema: dict[str, Any] = {
                "type": "object",
                "properties": {},
                "additionalProperties": _JSON_VALUE,
                "anyOf": distinct,
            }
            merged.append(MethodError(code, union_schema, description=description))
    return tuple(merged)


def build_worker_relay_spec(
    inner_entries: Iterable[Any],
    allowed_methods: Iterable[str],
) -> MethodSpec:
    """Build the IPC-only MethodSpec for ``worker.channel.request``."""

    admitted_names = _validate_allowed_methods(allowed_methods)
    specs = {spec.name: spec for spec in (_extract_spec(entry) for entry in inner_entries)}
    missing = tuple(name for name in admitted_names if name not in specs)
    if missing:
        raise MethodSpecError(
            f"{RELAY_METHOD}: missing inner MethodSpec declarations for allowlisted "
            f"methods: {', '.join(missing)}"
        )

    error_sets: list[Iterable[MethodError]] = [
        OUTER_ERRORS,
        *(specs[name].errors for name in admitted_names),
    ]
    return MethodSpec(
        name=RELAY_METHOD,
        owner="daemon.sessions",
        params_schema=PARAMS_SCHEMA,
        result_schema=RESULT_SCHEMA,
        errors=_merge_error_declarations(error_sets),
        mode="unary",
        mutates=True,
        retry="never",
        audience=("bound-agent", "internal"),
        http_exposed=False,
        http_binding=None,
        confirmation="none",
        ipc_param_validation="handler",
        idempotency=IdempotencySpec(mode="never", scope="worker-channel-request"),
    )


__all__ = [
    "OUTER_ERRORS",
    "PARAMS_SCHEMA",
    "RELAY_METHOD",
    "RESULT_SCHEMA",
    "build_worker_relay_spec",
]
