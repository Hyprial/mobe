"""Legacy-compatible params and producer-shaped results for agent administration.

IPC validation remains handler-owned. Open params objects use an explicit JSON
union because MethodSpec rejects a literal ``additionalProperties: true``.
"""


from ..entity import agent_status_row

ANY_JSON = {"type": ["string", "number", "boolean", "null", "array", "object"]}
STRING = {"type": "string", "minLength": 1}
NULL_STRING = {"type": ["string", "null"], "minLength": 1}
NON_NEGATIVE_INTEGER = {"type": "integer", "minimum": 0}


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


GET_PARAMS = params_schema({"name": STRING}, ("name",))
READINESS_PARAMS = params_schema(
    {
        "name": STRING,
        "role": STRING,
        "harness": NULL_STRING,
        "tools": {"type": ["array", "null"], "items": STRING},
        "workPaths": {"type": ["array", "null"], "items": STRING},
        "forgejoIdentity": {"type": "boolean"},
        "timeoutSeconds": {"type": "number"},
        "cwd": NULL_STRING,
        "expectLogin": NULL_STRING,
        "forgejoHost": NULL_STRING,
    },
    ("name", "role"),
)
GRANT_PARAMS = params_schema(
    {
        "actor": STRING,
        "grantId": STRING,
        "capability": STRING,
        "scope": STRING,
        "revision": {"type": "integer", "minimum": 1},
    },
    ("actor", "grantId", "capability", "scope", "revision"),
)
GRANTS_PARAMS = params_schema({"actor": NULL_STRING, "audit": ANY_JSON})
REVOKE_PARAMS = params_schema(
    {"actor": STRING, "grantId": STRING}, ("actor", "grantId")
)
UNBLOCK_PARAMS = params_schema({"name": STRING}, ("name",))
RESTORE_POLICY_PARAMS = params_schema(
    {"name": STRING, "policy": STRING, "list": ANY_JSON}
)
RESTORE_THRESHOLD_PARAMS = params_schema(
    {"thresholdMs": NON_NEGATIVE_INTEGER}, ("thresholdMs",)
)

GET_RESULT = object_schema(
    {
        "ok": {"const": True},
        "agent": agent_status_row(with_activity=False, include_user_agent=True),
    },
    ("ok", "agent"),
)

READINESS_CHECK = object_schema(
    {
        "name": {"type": "string"},
        "status": {"enum": ["pass", "blocked", "unknown"]},
        "detail": {"type": "string"},
        "action": {"type": "string"},
    },
    ("name", "status", "detail"),
)
READINESS_RESULT = object_schema(
    {
        "ok": {"const": True},
        "ready": {"type": "boolean"},
        "status": {"enum": ["ready", "not-ready"]},
        "actor": {"type": "string"},
        "harness": {"type": "string"},
        "role": {"type": "string"},
        "mode": {"type": "string"},
        "running": {"type": "boolean"},
        "configRevision": NULL_STRING,
        "publishedRevisions": {"type": "array", "items": {"type": "string"}},
        "reloadRequired": {"type": ["boolean", "null"]},
        "identity": NULL_STRING,
        "checks": {"type": "array", "items": READINESS_CHECK},
        "limits": {"type": "array", "items": {"type": "string"}},
        "modeReason": NULL_STRING,
    },
    (
        "ok",
        "ready",
        "status",
        "actor",
        "harness",
        "role",
        "mode",
        "running",
        "configRevision",
        "publishedRevisions",
        "reloadRequired",
        "identity",
        "checks",
        "limits",
        "modeReason",
    ),
)

CAPABILITY_GRANT = object_schema(
    {
        "actor": STRING,
        "entityToken": STRING,
        "grantId": STRING,
        "capability": STRING,
        "scope": {"type": "string"},
        "grantedBy": STRING,
        "revision": {"type": "integer", "minimum": 1},
    },
    ("actor", "entityToken", "grantId", "capability", "scope", "grantedBy", "revision"),
)
GRANT_RESULT = object_schema(
    {"ok": {"const": True}, "grant": CAPABILITY_GRANT}, ("ok", "grant")
)
GRANT_JOURNAL_ENTRY = object_schema(
    {
        "seq": {"type": "integer"},
        "atMs": {"type": "integer"},
        "actor": {"type": "string"},
        "entityToken": {"type": "string"},
        "action": {"type": "string"},
        "grantId": {"type": "string"},
        "capability": NULL_STRING,
        "scope": NULL_STRING,
        "by": {"type": "string"},
        "revision": {"type": ["integer", "null"]},
        "note": NULL_STRING,
    },
    (
        "seq",
        "atMs",
        "actor",
        "entityToken",
        "action",
        "grantId",
        "capability",
        "scope",
        "by",
        "revision",
        "note",
    ),
)
GRANTS_RESULT = {
    **object_schema(
        {
            "ok": {"const": True},
            "grants": {"type": "array", "items": CAPABILITY_GRANT},
            "journal": {"type": "array", "items": GRANT_JOURNAL_ENTRY},
        },
        ("ok",),
    ),
    "oneOf": [
        {"type": "object", "required": ["grants"]},
        {"type": "object", "required": ["journal"]},
    ],
}
REVOKE_RESULT = object_schema(
    {"ok": {"const": True}, "revoked": {"type": "boolean"}}, ("ok", "revoked")
)
UNBLOCK_RESULT = object_schema(
    {"actor": STRING, "changed": {"type": "boolean"}}, ("actor", "changed")
)
RESTORE_POLICY_RESULT = {
    **object_schema(
        {
            "ok": {"const": True},
            "restoreThresholdMs": NON_NEGATIVE_INTEGER,
            "agents": {
                "type": "object",
                "additionalProperties": {"enum": ["active", "always", "never"]},
            },
            "degradedReason": {"type": "string"},
            "actor": STRING,
            "policy": {"enum": ["active", "always", "never"]},
        },
        ("ok", "restoreThresholdMs"),
    ),
    "oneOf": [
        {"type": "object", "required": ["agents"]},
        {"type": "object", "required": ["actor", "policy"]},
    ],
}
RESTORE_THRESHOLD_RESULT = object_schema(
    {"ok": {"const": True}, "restoreThresholdMs": NON_NEGATIVE_INTEGER},
    ("ok", "restoreThresholdMs"),
)
