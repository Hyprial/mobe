"""IPC network methods bound to the existing forwarding operations."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.ports import NetworkPort
from mobe.kernel import EXPOSURE_KINDS, UNREVOKED_CODES, HttpBinding, IdentityBinding, MethodError, MethodSpec, ipc_errors

_JSON = {"type": ["string", "number", "boolean", "null", "array", "object"]}
_PRIVATE = {"x-mobe-http-forbidden": True}
_PORT = {"type": "integer", "minimum": 1, "maximum": 65535}
_OPTIONAL_PORT = {**_PORT, "type": ["integer", "null"]}
_GATEWAY = {
    "type": "object",
    "properties": {"ready": {"type": "boolean"}, "port": _OPTIONAL_PORT, "exposurePort": _OPTIONAL_PORT},
    "required": ["ready", "port", "exposurePort"],
    "additionalProperties": False,
}
_KIND = {"enum": sorted(EXPOSURE_KINDS)}
_EXPOSURE = {
    "type": "object",
    "properties": {
        "port": _PORT,
        "target": {"type": "string", **_PRIVATE},
        "proxyProtocol": {"enum": ["v2", "none"]},
        "kind": _KIND,
    },
    "required": ["port", "target", "proxyProtocol"],
    "additionalProperties": False,
}
_EXPOSURES = {
    "type": "object",
    "properties": {
        "exposures": {"type": "array", "items": _EXPOSURE},
        "rejected": {"type": "array", "items": {
            "type": "object", "properties": {"exposure": {**_JSON, **_PRIVATE}, "reason": {"type": "string", **_PRIVATE}},
            "required": ["exposure", "reason"], "additionalProperties": False,
        }},
    },
    "required": ["exposures", "rejected"], "additionalProperties": False,
}
_EXPOSE_RESULT = {"type": "object", "properties": {"exposure": _EXPOSURE},
                  "required": ["exposure"], "additionalProperties": False}
_UNREVOKED = {
    "type": "object",
    "properties": {
        "org": {"type": "string"},
        "grantId": {"type": ["string", "null"]},
        "code": {"enum": sorted(UNREVOKED_CODES)},
    },
    "required": ["org", "grantId", "code"],
    "additionalProperties": False,
}
_UNEXPOSE_RESULT = {"type": "object", "properties": {
    "port": {"type": "integer"}, "removed": {"const": True},
    "unrevoked": {"type": "array", "items": _UNREVOKED}},
    "required": ["port", "removed", "unrevoked"], "additionalProperties": False}
_PEER_RESULT = {"type": "object", "properties": {
    "addr": {"type": "string"}, "found": {"type": "boolean"}, "key": _JSON},
    "required": ["addr", "found"], "additionalProperties": False}


_STORED_EXPOSURE_ERRORS = {
    "FORWARD_PROTOCOL": "the saved network exposures cannot be read or have an unsupported format",
}


def _spec(name, result, properties, *, mutates):
    http = name in {"network.expose", "network.exposures", "network.modelGateway"}
    binding = HttpBinding(
        IdentityBinding("none"), params_constraints={"type": "object", "required": ["port"]},
    ) if name == "network.expose" else None
    return MethodSpec(
        name=name, owner="daemon.forwarding", params_schema={
            "type": "object", "properties": properties, "additionalProperties": False if http else _JSON,
        }, result_schema=result,
        errors=tuple(MethodError(code, description="" if mutates else _STORED_EXPOSURE_ERRORS.get(code, "")) for code in (
            ipc_errors.INVALID_ARGUMENT, ipc_errors.DAEMON_RESTORING, ipc_errors.DAEMON_ERROR,
            *((ipc_errors.MODEL_GATEWAY_PROXY_UNSUPPORTED,) if name == "network.expose"
              else ("FORWARD_PROTOCOL",)),
            *(("FORWARDING_UNAVAILABLE", "SIDECAR_EXPOSE_UNSUPPORTED")
              if mutates else ()),
        )), mode="unary", mutates=mutates, retry="never" if mutates else "safe",
        audience=("local-operator",), http_exposed=http, http_binding=binding, confirmation="none",
        ipc_param_validation="schema" if name == "network.modelGateway" else "handler",
    )


EXPOSE = _spec("network.expose", _EXPOSE_RESULT, {
    "port": _PORT, "target": {"type": "string", **_PRIVATE},
    "proxyProtocol": {"type": "string", **_PRIVATE}, "kind": {**_KIND, **_PRIVATE},
}, mutates=True)
UNEXPOSE = _spec("network.unexpose", _UNEXPOSE_RESULT, {"port": {"type": "integer"}}, mutates=True)
EXPOSURES = _spec("network.exposures", _EXPOSURES, {}, mutates=False)
MODEL_GATEWAY = _spec("network.modelGateway", _GATEWAY, {}, mutates=False)
PEER_KEY = _spec("network.peerKey", _PEER_RESULT, {"addr": {"type": "string"}}, mutates=True)


def expose(
    app: NetworkPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.network_expose(params)


def unexpose(
    app: NetworkPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.network_unexpose(params)


def exposures(
    app: NetworkPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.network_exposures()


def model_gateway(
    app: NetworkPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.network_model_gateway()


def peer_key(
    app: NetworkPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.network_peer_key(params)


NETWORK_BINDINGS = ((EXPOSE, expose), (UNEXPOSE, unexpose), (EXPOSURES, exposures), (MODEL_GATEWAY, model_gateway), (PEER_KEY, peer_key))
