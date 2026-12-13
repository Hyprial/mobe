# Decision record (N2/N7 daemon proxy request catalog, 2026-12-12):
# - Expose daemon.proxy.get, daemon.proxy.set, and daemon.proxy.test as closed
#   unary local-operator methods with HTTP IdentityBinding("none").
# - Treat daemon.proxy.test as an effect with write protections (mutates=True,
#   retry="never"), accepting only expectedRevision and enforcing closed leg
#   and verdict invariants in its result schema.
# - Preauthorize via app._is_local_operator(params, trusted_message_origin)
#   before parameter schema validation and fail closed when the origin is not
#   ipc or the operator check is absent, returns false, or raises.
# - Keep edge free of core.app imports and class-name matching. The app.daemon_proxy port
#   supplies the DaemonProxyRequests adapter which maps typed domain errors to
#   DaemonRequestError, while unexpected exceptions fold to DAEMON_ERROR.
"""Daemon request catalog declarations and handlers for daemon.proxy.*."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import (
    DaemonRequestError,
    HttpBinding,
    IdentityBinding,
    IdempotencySpec,
    MethodError,
    MethodSpec,
    ipc_errors,
)

_REVISION = {"type": "integer", "minimum": 0, "maximum": 9007199254740991}
_MODE = {"type": "string", "enum": ["auto", "off", "custom"]}
_SOURCE = {
    "type": "string",
    "enum": ["environment", "system", "custom", "direct", "unavailable"],
}
_ENDPOINT = {"type": "string", "minLength": 1, "maxLength": 512}
_NO_PROXY = {
    "type": "array",
    "maxItems": 128,
    "items": {"type": "string", "minLength": 1, "maxLength": 255},
}

GET_PARAMS = {
    "type": "object",
    "properties": {},
    "required": [],
    "additionalProperties": False,
}

SET_PARAMS = {
    "type": "object",
    "properties": {
        "expectedRevision": _REVISION,
        "mode": _MODE,
        "noProxy": _NO_PROXY,
        "endpoint": _ENDPOINT,
    },
    "required": ["expectedRevision", "mode", "noProxy"],
    "additionalProperties": False,
    "oneOf": [
        {
            "type": "object",
            "properties": {"mode": {"const": "custom"}},
            "required": ["endpoint"],
        },
        {
            "type": "object",
            "properties": {"mode": {"enum": ["auto", "off"]}},
            "not": {"type": "object", "required": ["endpoint"]},
        },
    ],
}

PROXY_RESULT = {
    "type": "object",
    "properties": {
        "revision": _REVISION,
        "mode": _MODE,
        "source": _SOURCE,
        "noProxy": _NO_PROXY,
        "endpoint": _ENDPOINT,
    },
    "required": ["revision", "mode", "source", "noProxy"],
    "additionalProperties": False,
    "oneOf": [
        {
            "type": "object",
            "properties": {"mode": {"const": "custom"}, "source": {"const": "custom"}},
            "required": ["endpoint"],
        },
        {
            "type": "object",
            "properties": {"mode": {"const": "off"}, "source": {"const": "direct"}},
            "not": {"type": "object", "required": ["endpoint"]},
        },
        {
            "type": "object",
            "properties": {
                "mode": {"const": "auto"},
                "source": {"enum": ["environment", "system", "direct", "unavailable"]},
            },
            "not": {"type": "object", "required": ["endpoint"]},
        },
    ],
}

REVISION_CONFLICT_DATA = {
    "type": "object",
    "properties": {"currentRevision": _REVISION},
    "required": ["currentRevision"],
    "additionalProperties": False,
}

_TEST_ROUTE = {"type": "string", "enum": ["direct", "proxy"]}
_TEST_VERDICT = {"type": "string", "enum": ["direct", "working", "same_exit", "bypassed", "failed"]}
_FAILED_LEG_STATUS = {
    "type": "string",
    "enum": ["timeout", "tls_error", "http_error", "invalid_response", "network_error"],
}
_LEG_STATUS = {"type": "string", "enum": ["ok", *_FAILED_LEG_STATUS["enum"]]}
_ELAPSED_MS = {"type": "integer", "minimum": 0, "maximum": 5000}
_EXIT_ADDRESS = {
    "type": "string",
    "minLength": 3,
    "maxLength": 45,
    "pattern": (
        "^(?:(?:(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\\.){3}"
        "(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])|"
        "[0-9a-fA-F]*:[0-9a-fA-F]*:[0-9a-fA-F:.]*)$"
    ),
}
_LOCATION = {"type": "string", "pattern": "^[A-Z]{2}$"}


def _leg_schema(*, allow_proxy: bool) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "status": _LEG_STATUS,
            "elapsedMs": _ELAPSED_MS,
            "usedProxy": {"type": "boolean"} if allow_proxy else {"type": "boolean", "const": False},
            "exitAddress": _EXIT_ADDRESS,
            "location": _LOCATION,
        },
        "required": ["status", "elapsedMs", "usedProxy"],
        "additionalProperties": False,
        "if": {"type": "object", "properties": {"status": _FAILED_LEG_STATUS}},
        "then": {
            "allOf": [
                {"type": "object", "not": {"type": "object", "required": ["exitAddress"]}},
                {"type": "object", "not": {"type": "object", "required": ["location"]}},
            ]
        },
    }


def _direct_branch(verdict: str, status: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "route": {"const": "direct"},
            "verdict": {"const": verdict},
            "direct": {"type": "object", "properties": {"status": status}},
        },
        "not": {"type": "object", "required": ["through"]},
    }


def _proxy_branch(
    verdict: str,
    through_props: dict[str, Any],
    *,
    direct_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    props: dict[str, Any] = {
        "route": {"const": "proxy"},
        "verdict": {"const": verdict},
        "through": {"type": "object", "properties": through_props},
    }
    if direct_status is not None:
        props["direct"] = {"type": "object", "properties": {"status": direct_status}}
    return {"type": "object", "properties": props, "required": ["through"]}


_DIRECT_LEG = _leg_schema(allow_proxy=False)
_THROUGH_LEG = _leg_schema(allow_proxy=True)

TEST_PARAMS = {
    "type": "object",
    "properties": {"expectedRevision": _REVISION},
    "required": ["expectedRevision"],
    "additionalProperties": False,
}

TEST_RESULT = {
    "type": "object",
    "properties": {
        "revision": _REVISION,
        "route": _TEST_ROUTE,
        "direct": _DIRECT_LEG,
        "through": _THROUGH_LEG,
        "verdict": _TEST_VERDICT,
    },
    "required": ["revision", "route", "direct", "verdict"],
    "additionalProperties": False,
    "oneOf": [
        _direct_branch("direct", {"const": "ok"}),
        _direct_branch("failed", _FAILED_LEG_STATUS),
        _proxy_branch("failed", {"status": _FAILED_LEG_STATUS}),
        _proxy_branch("bypassed", {"status": {"const": "ok"}, "usedProxy": {"const": False}}),
        _proxy_branch("working", {"status": {"const": "ok"}, "usedProxy": {"const": True}}),
        _proxy_branch(
            "same_exit",
            {"status": {"const": "ok"}, "usedProxy": {"const": True}},
            direct_status={"const": "ok"},
        ),
    ],
}

GET_SPEC = MethodSpec(
    name="daemon.proxy.get",
    owner="daemon.proxy",
    params_schema=GET_PARAMS,
    result_schema=PROXY_RESULT,
    errors=(
        MethodError(
            ipc_errors.CALLER_NOT_AUTHORIZED,
            description="Only an admitted local operator may read daemon proxy settings.",
        ),
        MethodError(
            ipc_errors.INVALID_ARGUMENT,
            description="Request parameters do not match the declared schema.",
        ),
        MethodError(
            ipc_errors.SERVICE_UNAVAILABLE,
            description="Daemon proxy settings are unavailable.",
        ),
        MethodError(
            ipc_errors.DAEMON_ERROR,
            description="Daemon proxy operation failed.",
        ),
    ),
    mode="unary",
    mutates=False,
    retry="safe",
    audience=("local-operator",),
    http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none",
    idempotency=IdempotencySpec(mode="safe", scope="daemon-proxy-read"),
)

SET_SPEC = MethodSpec(
    name="daemon.proxy.set",
    owner="daemon.proxy",
    params_schema=SET_PARAMS,
    result_schema=PROXY_RESULT,
    errors=(
        MethodError(
            ipc_errors.CALLER_NOT_AUTHORIZED,
            description="Only an admitted local operator may change daemon proxy settings.",
        ),
        MethodError(
            ipc_errors.INVALID_ARGUMENT,
            description="Daemon proxy settings are invalid.",
        ),
        MethodError(
            ipc_errors.PROXY_REVISION_CONFLICT,
            data_schema=REVISION_CONFLICT_DATA,
            description="Daemon proxy settings changed since the expected revision.",
        ),
        MethodError(
            ipc_errors.SERVICE_UNAVAILABLE,
            description="Daemon proxy settings are unavailable.",
        ),
        MethodError(
            ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
            description="The daemon could not confirm the change. Reload settings before retrying.",
        ),
        MethodError(
            ipc_errors.DAEMON_ERROR,
            description="Daemon proxy operation failed.",
        ),
    ),
    mode="unary",
    mutates=True,
    retry="never",
    audience=("local-operator",),
    http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="daemon-proxy-revision"),
)

TEST_SPEC = MethodSpec(
    name="daemon.proxy.test",
    owner="daemon.proxy",
    params_schema=TEST_PARAMS,
    result_schema=TEST_RESULT,
    errors=(
        MethodError(
            ipc_errors.CALLER_NOT_AUTHORIZED,
            description="Only an admitted local operator may test daemon proxy settings.",
        ),
        MethodError(
            ipc_errors.INVALID_ARGUMENT,
            description="Request parameters do not match the declared schema.",
        ),
        MethodError(
            ipc_errors.PROXY_REVISION_CONFLICT,
            data_schema=REVISION_CONFLICT_DATA,
            description="Daemon proxy settings changed since the expected revision.",
        ),
        MethodError(
            ipc_errors.SERVICE_UNAVAILABLE,
            description=(
                "Daemon proxy test is unavailable or another test is already running for this home."
            ),
        ),
        MethodError(
            ipc_errors.DAEMON_ERROR,
            description="Daemon proxy operation failed.",
        ),
    ),
    mode="unary",
    mutates=True,
    retry="never",
    audience=("local-operator",),
    http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="daemon-proxy-test"),
)


def preauthorize(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> None:
    """Require an admitted local operator before parameter schema validation."""
    check = getattr(app, "_is_local_operator", None)
    admitted = False
    if callable(check):
        try:
            admitted = bool(check(params, trusted_message_origin))
        except Exception:
            admitted = False
    if trusted_message_origin != "ipc" or not admitted:
        raise DaemonRequestError(
            ipc_errors.CALLER_NOT_AUTHORIZED,
            "Daemon proxy methods require an admitted local operator.",
        )


def _port_method(app: Any, attr: str) -> Any:
    fn = getattr(getattr(app, "daemon_proxy", None), attr, None)
    if not callable(fn):
        raise DaemonRequestError(
            ipc_errors.SERVICE_UNAVAILABLE,
            "Daemon proxy service is unavailable.",
        )
    return fn


def handle_get(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> dict[str, Any]:
    """Read this home's saved daemon proxy settings and resolved source."""
    del params, trusted_message_origin
    get_fn = _port_method(app, "get")
    try:
        return get_fn()
    except DaemonRequestError:
        raise
    except Exception:
        pass
    raise DaemonRequestError(ipc_errors.DAEMON_ERROR, "Daemon proxy operation failed.")


def handle_set(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> dict[str, Any]:
    """Validate and atomically replace this home's daemon proxy settings."""
    del trusted_message_origin
    set_fn = _port_method(app, "set")
    try:
        return set_fn(
            expected_revision=params["expectedRevision"],
            mode=params["mode"],
            no_proxy=list(params["noProxy"]),
            endpoint=params.get("endpoint"),
        )
    except DaemonRequestError:
        raise
    except Exception:
        pass
    raise DaemonRequestError(ipc_errors.DAEMON_ERROR, "Daemon proxy operation failed.")


def handle_test(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> dict[str, Any]:
    """Run a bounded link test against the saved daemon proxy revision."""
    del trusted_message_origin
    if app.network_isolated:
        raise DaemonRequestError(
            ipc_errors.SERVICE_UNAVAILABLE,
            "Public link tests are disabled in network isolation.",
        )
    test_fn = _port_method(app, "test")
    try:
        return test_fn(expected_revision=params["expectedRevision"])
    except DaemonRequestError:
        raise
    except Exception:
        pass
    raise DaemonRequestError(ipc_errors.DAEMON_ERROR, "Daemon proxy operation failed.")


BINDINGS = (
    (GET_SPEC, handle_get),
    (SET_SPEC, handle_set),
    (TEST_SPEC, handle_test),
)

__all__ = [
    "BINDINGS",
    "GET_PARAMS",
    "GET_SPEC",
    "PROXY_RESULT",
    "REVISION_CONFLICT_DATA",
    "SET_PARAMS",
    "SET_SPEC",
    "TEST_PARAMS",
    "TEST_RESULT",
    "TEST_SPEC",
    "handle_get",
    "handle_set",
    "handle_test",
    "preauthorize",
]
