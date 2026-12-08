"""Local operator IPC admission for an exact signed owner device event."""

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors


def _object(properties):
    return {"type": "object", "properties": properties, "required": sorted(properties), "additionalProperties": False}


_TEXT = {"type": "string", "minLength": 1, "maxLength": 4096}
_GENERATION = {"type": "integer", "minimum": 1, "maximum": 9007199254740991}
_EVENT = _object({
    **dict.fromkeys(("authority", "issuer", "device", "keyId", "publicKey", "purpose", "signature"), _TEXT),
    "state": {"enum": ["active", "revoked"]}, "generation": _GENERATION,
})

def _spec(name, mutates, parameters, *, public_event=False):
    retry = "never" if mutates else "safe"
    return MethodSpec(
        name=name, owner="daemon.identity", mode="unary", mutates=mutates,
        retry=retry, confirmation="none", audience=("local-operator",), http_exposed=False,
        idempotency=IdempotencySpec(mode=retry, scope="owner-home-device"),
        params_schema=_object(parameters),
        result_schema=_object({"device": _TEXT, "state": {"enum": ["absent", "active", "revoked", "conflict"]},
                               "scope": {"const": "local"}, "loginGeneration": _GENERATION,
                               **({"event": _EVENT} if public_event else {})}),
        errors=tuple(MethodError(code=code, description=message) for code, message in (
            (ipc_errors.CALLER_NOT_AUTHORIZED, "A local owner operator with a current bound login is required."),
            (ipc_errors.INVALID_ARGUMENT, "The signed device event or its subject is invalid."),
            (ipc_errors.DAEMON_UNAVAILABLE, "The owner-home device history could not be confirmed."),
        )),
    )


APPROVE_DEVICE = _spec("user.device.approve", True, {"event": _EVENT, "loginGeneration": _GENERATION})
REGISTER_LOCAL_DEVICE = _spec("user.device.registerLocal", True, {
    "device": {"type": "string", "pattern": "^d\\.[0-9a-f]{32}$"},
    "keyId": _TEXT, "generation": _GENERATION, "state": {"enum": ["active", "revoked"]},
    "loginGeneration": _GENERATION,
}, public_event=True)
DEVICE_STATUS = _spec("user.device.status", False, {"device": {"type": "string", "pattern": "^d\\.[0-9a-f]{32}$"}})


def admit(app, params, *, trusted_message_origin=None):
    app._admit_owner_device(params, trusted_message_origin)


def handle(app, params, *, trusted_message_origin=None):
    return app._local_owner_device_state(params)
