"""Legacy-compatible schemas for config rebind and agent-home migration.

Params stay open because the authoritative migration handler owns validation.
Result envelopes are closed at the producer boundary; rebind receipt and
validation details remain open producer-owned objects.
"""

ANY_JSON = {"type": ["string", "number", "boolean", "null", "array", "object"]}
STRING = {"type": "string", "minLength": 1}
NULL_STRING = {"type": ["string", "null"], "minLength": 1}
OPEN_OBJECT = {"type": "object", "additionalProperties": ANY_JSON}


def object_schema(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def params_schema(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": ANY_JSON,
    }


REBIND_PARAMS = params_schema(
    {
        "name": STRING,
        "source": STRING,
        "rollbackReceiptId": STRING,
        "dryRun": {"type": "boolean"},
    },
    ("name",),
)
PREFLIGHT_PARAMS = params_schema(
    {"agent": STRING, "manifest": ANY_JSON},
    ("agent", "manifest"),
)
EXECUTE_PARAMS = params_schema(
    {"agent": STRING, "migrationId": STRING},
    ("agent", "migrationId"),
)
ROLLBACK_PARAMS = params_schema(
    {"agent": STRING, "migrationId": STRING, "authorizationWindow": ANY_JSON},
    ("agent", "migrationId", "authorizationWindow"),
)

PREFLIGHT_RESULT = object_schema(
    {
        "ok": {"const": True},
        "agent": STRING,
        "migrationId": STRING,
        "planDigest": STRING,
        "createdAtMs": {"type": "integer"},
        "persisted": {"const": True},
    },
    ("ok", "agent", "migrationId", "planDigest", "createdAtMs", "persisted"),
)

MIGRATION_RECORD = object_schema(
    {
        "schemaVersion": {"const": 1},
        "migrationId": STRING,
        "planDigest": STRING,
        "actor": STRING,
        "phase": {
            "enum": [
                "planned",
                "staged",
                "published",
                "bound",
                "complete",
                "rolling-back",
                "rolled-back",
                "failed",
                "rollback-failed",
            ]
        },
        "startedAtMs": {"type": "integer"},
        "updatedAtMs": {"type": "integer"},
        "deadlineMs": {"type": "integer"},
        "nextResponsible": STRING,
        "failurePhase": NULL_STRING,
        "failureCategory": NULL_STRING,
    },
    (
        "schemaVersion",
        "migrationId",
        "planDigest",
        "actor",
        "phase",
        "startedAtMs",
        "updatedAtMs",
        "deadlineMs",
        "nextResponsible",
        "failurePhase",
        "failureCategory",
    ),
)
MIGRATION_RESULT = object_schema(
    {"ok": {"const": True}, "migration": MIGRATION_RECORD},
    ("ok", "migration"),
)

REBIND_RESULT = object_schema(
    {
        "ok": {"const": True},
        "name": STRING,
        "dryRun": {"type": "boolean"},
        "state": STRING,
        "receiptId": NULL_STRING,
        "beforeHash": NULL_STRING,
        "afterHash": NULL_STRING,
        "beforeConfigDigest": NULL_STRING,
        "afterConfigDigest": NULL_STRING,
        "source": NULL_STRING,
        "target": NULL_STRING,
        "projectionChanges": {"type": "array", "items": ANY_JSON},
        "receipt": OPEN_OBJECT,
        "validation": OPEN_OBJECT,
    },
    (
        "ok",
        "name",
        "dryRun",
        "state",
        "receiptId",
        "beforeHash",
        "afterHash",
        "beforeConfigDigest",
        "afterConfigDigest",
        "source",
        "target",
        "projectionChanges",
        "receipt",
    ),
)

INVALID_ARGUMENT_DATA = object_schema(
    {"category": STRING, "phase": STRING, "actor": STRING},
    ("category", "phase", "actor"),
)
REBIND_IN_PROGRESS_DATA = object_schema(
    {"receiptId": STRING, "phase": STRING},
    ("receiptId", "phase"),
)
_QUIESCENCE_PROOF = object_schema(
    {
        "quiescent": {"type": "boolean"},
        "desired": {"type": "boolean"},
        "runtime": {"type": "boolean"},
        "desiredStateReadable": {"type": "boolean"},
        "desiredRows": {"type": "array", "items": OPEN_OBJECT},
        "supervisorRunning": {"type": ["boolean", "null"]},
        "activeRuntimeLaunch": {"type": "boolean"},
        "destroyReserved": {"type": "boolean"},
        "binding": {"type": ["object", "null"], "additionalProperties": ANY_JSON},
        "proofSource": STRING,
    },
    (
        "quiescent",
        "desired",
        "runtime",
        "desiredStateReadable",
        "desiredRows",
        "supervisorRunning",
        "activeRuntimeLaunch",
        "destroyReserved",
        "binding",
        "proofSource",
    ),
)
_UNFENCEABLE_PROOF = object_schema(
    {"proofSource": STRING, "fenceAvailable": {"const": False}},
    ("proofSource", "fenceAvailable"),
)
REBIND_QUIESCENCE_DATA = {
    **object_schema(
        {
            **_QUIESCENCE_PROOF["properties"],
            **_UNFENCEABLE_PROOF["properties"],
        }
    ),
    "oneOf": [_QUIESCENCE_PROOF, _UNFENCEABLE_PROOF],
}
