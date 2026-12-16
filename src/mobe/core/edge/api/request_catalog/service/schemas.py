"""Schemas for the service manager's actual response shapes."""

from mobe.kernel import EXPOSURE_KINDS, ipc_errors


def ipc_only(schema):
    return {**schema, "x-mobe-http-forbidden": True}


def obj(properties, *, public=None):
    if public is not None:
        properties = {
            name: schema if name in public else ipc_only(schema)
            for name, schema in properties.items()
        }
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


MAPPING_ERRORS = (
    ipc_errors.INVALID_ARGUMENT, ipc_errors.SERVICE_INVALID_TARGET, ipc_errors.SERVICE_PORT_IN_USE,
    ipc_errors.SERVICE_UNAVAILABLE, ipc_errors.SERVICE_NOT_REGISTERED,
    ipc_errors.SERVICE_SIDECAR_UNSUPPORTED, ipc_errors.SERVICE_REGISTRY_INVALID,
    ipc_errors.SERVICE_DEVICE_UNAVAILABLE, ipc_errors.SERVICE_NOT_AUTHORIZED,
)
STR = {"type": "string"}
NSTR = {"type": ["string", "null"]}
NINT = {"type": ["integer", "null"]}
NAME = {"type": "string", "pattern": r"^[a-z0-9][a-z0-9_-]{0,62}(?![\s\S])"}
SOURCE = {"enum": ["discovery", "orgfs", "cache"]}
ENTRY = obj({
    "name": NAME, "deviceId": STR, "remotePort": {"type": "integer"},
    "protocol": STR, "localPort": NINT, "usage": NSTR,
    "env": {"type": "object", "additionalProperties": STR}, "auth": STR, "guide": STR,
}, public={"name", "localPort"})
ROW = obj({
    "name": NAME, "deviceId": NSTR, "remotePort": NINT, "recordGeneration": NINT,
    "localPort": NINT, "activeConnections": {"type": "integer", "minimum": 0},
    "path": {"enum": ["direct", "relay", "unknown"]},
    "pathDetail": NSTR, "observedAtMs": {"type": ["integer", "null"], "minimum": 0},
    "lastDialState": {"enum": ["unknown", "ok", "error"]},
    "lastDialMs": {"type": ["number", "null"], "minimum": 0}, "lastError": NSTR,
    "lastErrorAtMs": {"type": ["integer", "null"], "minimum": 0},
    "state": {"enum": ["failed", "listening"]},
    "errorCode": {"enum": [None, *MAPPING_ERRORS]},
}, public={"name", "state", "localPort", "errorCode"})
REGISTRY = obj({
    "source": SOURCE, "spaceId": NSTR, "owner": NSTR, "error": NSTR, "failed": {"type": "boolean"},
}, public={"source", "failed"})
_ENDPOINT_FIELDS = obj({
    "deviceId": STR,
    "port": {"type": "integer", "minimum": 1, "maximum": 65535},
    "name": {**NSTR, "pattern": NAME["pattern"]},
    "protocol": {"enum": ["tcp", "http"]},
    "note": ipc_only(NSTR),
})
GRANT_ENDPOINT = {
    **_ENDPOINT_FIELDS,
    "properties": {**_ENDPOINT_FIELDS["properties"], "kind": {"enum": sorted(EXPOSURE_KINDS)}},
}
GRANT_RECIPIENT = {
    "anyOf": [
        {"const": "@members"},
        obj({"owner": STR, "deviceId": STR}),
    ]
}
TOMBSTONE_RECIPIENT = {"anyOf": [{"type": "null"}, *GRANT_RECIPIENT["anyOf"]]}
GRANT_VIEW = obj({
    "org": STR,
    "grantor": STR,
    "schemaVersion": {"type": "integer", "const": 1},
    "grantId": STR,
    "service": {"anyOf": [{"type": "null"}, GRANT_ENDPOINT]},
    "recipient": TOMBSTONE_RECIPIENT,
    "grantedAtMs": {"type": ["integer", "null"], "minimum": 0},
    "expiresAtMs": {"type": ["integer", "null"], "minimum": 0},
    "revokedAtMs": {"type": ["integer", "null"], "minimum": 0},
    "updatedAtMs": {"type": ["integer", "null"], "minimum": 0},
    "hasCredential": {"type": "boolean"},
    "effective": {"type": "boolean"},
})
RECEIVED_GRANT_VIEW = {
    **GRANT_VIEW,
    "properties": {
        **GRANT_VIEW["properties"],
        "keyStored": {"type": "boolean"},
        "entryId": {**NSTR, "pattern": r"^grant\.[a-z2-7]{52}$"},
        "connected": {"type": "boolean"},
        "serviceName": {**NSTR, "pattern": NAME["pattern"]},
    },
    "required": [*GRANT_VIEW["required"], "keyStored", "entryId", "connected", "serviceName"],
}

CREDENTIAL_REF = {
    "anyOf": [
        {"type": "null"},
        {
            "type": "object",
            "properties": {
                "entryId": {"type": "string", "minLength": 1},
                "fieldName": {"type": ["string", "null"], "minLength": 1},
            },
            "required": ["entryId"],
            "additionalProperties": False,
        },
    ]
}
GRANT_PARAMS = {
    "service.grant": {
        "type": "object",
        "properties": {
            "org": {"type": "string", "minLength": 1},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535},
            "device": {"type": "string", "minLength": 1},
            "confirmedBy": ipc_only({"type": "string", "minLength": 1}),
            "expiresAtMs": {"type": ["integer", "null"], "minimum": 0},
            "name": {"type": ["string", "null"], "minLength": 1},
            "protocol": {"enum": ["tcp", "http", None]},
            "note": {**NSTR, "description": "Omit to keep the current note on renewal. Null clears it."},
            "credential": {
                **CREDENTIAL_REF,
                "description": "A saved credential reference. Omit to keep the sealed value on renewal. Null clears it.",
            },
        },
        "required": ["org", "port", "device"],
        "additionalProperties": False,
    },
    "service.revoke": {
        "type": "object",
        "properties": {
            "org": {"type": "string", "minLength": 1},
            "grantId": {"type": "string", "minLength": 1},
        },
        "required": ["org", "grantId"],
        "additionalProperties": False,
    },
    "service.grants": {
        "type": "object",
        "properties": {
            "org": {"type": ["string", "null"], "minLength": 1},
            "port": {"type": ["integer", "null"], "minimum": 1, "maximum": 65535},
            "includeRevoked": {"type": "boolean"},
        },
        "required": [],
        "additionalProperties": False,
    },
}
RESULTS = {
    "service.connect": obj({
        "service": ROW, "env": {"type": "object", "additionalProperties": STR}, "auth": STR,
        "guide": STR, "safeGuide": {"type": "string", "pattern": r"^Use local port [0-9]{1,5} while the mapping is listening\.$"},
    }, public={"service", "safeGuide"}),
    "service.disconnect": obj({"name": STR, "removed": {"type": "boolean"}}),
    "service.guide": obj({
        "entry": ENTRY, "source": SOURCE,
        "safeGuide": {"const": "Connect the service, then use the assigned local port."},
    }),
    "service.list": obj({"services": {"type": "array", "items": ROW}, "registry": REGISTRY}),
    "service.grant": obj({"grant": GRANT_VIEW, "updated": {"type": "boolean"}}),
    "service.revoke": obj({"grantId": STR, "revoked": {"type": "boolean"}}),
    "service.grants": obj({
        "granted": {"type": "array", "items": GRANT_VIEW},
        "received": {"type": "array", "items": RECEIVED_GRANT_VIEW},
        "documentCount": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        "documentLimit": {"type": "integer", "minimum": 1},
        "limitedGrantors": {"type": "array", "items": obj({
            "org": STR,
            "grantor": NSTR,
            "reason": {"enum": ["documents", "bytes", "grantors", "deadline"]},
        })},
        "unreadableOrgs": {"type": "array", "items": STR},
    }),
}
