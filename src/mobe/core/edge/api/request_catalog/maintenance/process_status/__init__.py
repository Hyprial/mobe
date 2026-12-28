"""IPC-only declaration and legacy-compatible callback for daemon ``ps``.

Decision notes:
- ``ps`` stays IPC-only (``http_exposed=False``, ``http_binding=None``) and is
  scoped to ``local-operator``. Worker-channel relay and bootstrap phase
  boundaries continue to refuse ``ps`` outside this handler.
- ``ipc_param_validation="handler"`` with an open ``params_schema`` preserves
  exact legacy selector precedence and non-strict value tolerance in
  ``app.ps``: ``refresh is True`` wins over ``refreshTailnetStatus is
  True``, ``refreshOperationId`` is consulted only when it is a string, and
  unknown/extension parameters are tolerated without error.
- ``result_schema`` is one open composite object documenting every stable CLI,
  Lark, and blackbox/E2E field observed on the real ``ps`` producer while
  allowing additive projection keys at top-level and nested composite blocks.
- The single named callback ``ps`` delegates ``dict(params)`` directly to
  ``app.ps`` without re-authoring producer logic, preserving existing
  error surfaces and ``daemon.ipcStats`` attribution.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.ports import MaintenancePort
from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

_JSON: dict[str, Any] = {
    "type": ["string", "number", "boolean", "null", "array", "object"]
}
_STRING: dict[str, Any] = {"type": "string"}
_NULLABLE_STRING: dict[str, Any] = {"type": ["string", "null"]}
_INTEGER: dict[str, Any] = {"type": "integer"}
_NULLABLE_INTEGER: dict[str, Any] = {"type": ["integer", "null"]}
_NUMBER: dict[str, Any] = {"type": "number"}
_BOOLEAN: dict[str, Any] = {"type": "boolean"}
_NULLABLE_BOOLEAN: dict[str, Any] = {"type": ["boolean", "null"]}
_OPEN_OBJECT: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": _JSON,
}
_NULLABLE_OPEN_OBJECT: dict[str, Any] = {
    "type": ["object", "null"],
    "properties": {},
    "additionalProperties": _JSON,
}


def _open_object(
    properties: Mapping[str, Any],
    required: tuple[str, ...] = (),
    *,
    description: str | None = None,
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": dict(properties),
        "additionalProperties": _JSON,
    }
    if required:
        schema["required"] = list(required)
    if description is not None:
        schema["description"] = description
    return schema


_LIFECYCLE_SCHEMA = _open_object(
    {
        "running": _BOOLEAN,
        "crashed": _BOOLEAN,
        "lastError": _NULLABLE_STRING,
    },
    ("running", "crashed", "lastError"),
    description="Lifecycle consumer thread status from _lifecycle_status().",
)

_HOOK_LANE_SCHEMA = _open_object(
    {
        "name": _STRING,
        "events": {"type": "array", "items": _STRING},
        "accepted": _INTEGER,
        "overloaded": _INTEGER,
        "closed": _INTEGER,
        "delivered": _INTEGER,
        "failed": _INTEGER,
        "shut": _BOOLEAN,
    },
    (
        "name",
        "events",
        "accepted",
        "overloaded",
        "closed",
        "delivered",
        "failed",
        "shut",
    ),
    description="Per-lane daemon hook counters.",
)

_IPC_CLIENTS_SCHEMA = _open_object(
    {
        "active": _INTEGER,
        "highWater": _INTEGER,
        "limit": _INTEGER,
        "saturated": _BOOLEAN,
    },
    ("active", "highWater", "limit", "saturated"),
    description="Active IPC client connection gauge and cap.",
)

_IPC_STATS_SCHEMA = _open_object(
    {
        "sinceMs": _INTEGER,
        "processCpuSeconds": _NUMBER,
        "coverageCpuMs": _NUMBER,
        "methods": _OPEN_OBJECT,
        "sessionActor": _OPEN_OBJECT,
        "agentActor": _OPEN_OBJECT,
        "effectAdmission": _OPEN_OBJECT,
        "sessionPersistenceIo": _OPEN_OBJECT,
        "statePersistence": _OPEN_OBJECT,
        "runtime": _OPEN_OBJECT,
        "runtimeOverflowFolds": _INTEGER,
        "instrumentedCpuMs": _NUMBER,
        "ipcPathCpuMs": _NUMBER,
    },
    (
        "sinceMs",
        "processCpuSeconds",
        "coverageCpuMs",
        "methods",
        "sessionActor",
        "agentActor",
        "effectAdmission",
        "sessionPersistenceIo",
        "statePersistence",
        "runtime",
        "runtimeOverflowFolds",
        "instrumentedCpuMs",
        "ipcPathCpuMs",
    ),
    description="Per-method IPC cost counters and CPU reconciliation snapshot.",
)

_DAEMON_SCHEMA = _open_object(
    {
        "running": {
            **_BOOLEAN,
            "description": "True when the serving daemon answered ps (CLI probe/status/doctor/blackbox).",
        },
        "pid": {
            **_INTEGER,
            "description": "Current daemon process id (CLI status/restart).",
        },
        "epoch": {
            **_STRING,
            "description": "Current daemon boot epoch identifier (CLI status/restart, blackbox).",
        },
        "version": {
            **_STRING,
            "description": "Daemon package version string (CLI restart).",
        },
        "nodeId": {
            **_STRING,
            "description": "Local daemon node identifier (CLI status/workflow overview, blackbox).",
        },
        "owner": {
            **_STRING,
            "description": "Home-bound daemon owner identifier (blackbox).",
        },
        "socket": _STRING,
        "lifecycle": _LIFECYCLE_SCHEMA,
        "systemNotices": _NULLABLE_OPEN_OBJECT,
        "hooks": {"type": "array", "items": _HOOK_LANE_SCHEMA},
        "dispatchWithoutPacCount": _INTEGER,
        "dispatchConversationCount": _INTEGER,
        "fetchReceiptHints": _NULLABLE_OPEN_OBJECT,
        "dispatchCadence": _NULLABLE_OPEN_OBJECT,
        "dispatchState": _NULLABLE_OPEN_OBJECT,
        "dispatchOffers": _NULLABLE_OPEN_OBJECT,
        "holdRefresh": _NULLABLE_OPEN_OBJECT,
        "progressPublish": _NULLABLE_OPEN_OBJECT,
        "orphanCollection": _NULLABLE_OPEN_OBJECT,
        "ipcRequests": _NULLABLE_OPEN_OBJECT,
        "ipcClients": _IPC_CLIENTS_SCHEMA,
        "routineCoordinator": _NULLABLE_OPEN_OBJECT,
        "logWriter": _NULLABLE_OPEN_OBJECT,
        "ipcStats": _IPC_STATS_SCHEMA,
        "degradedRedemption": _NULLABLE_OPEN_OBJECT,
        "statePersistenceLatency": _OPEN_OBJECT,
    },
    (
        "running",
        "pid",
        "epoch",
        "version",
        "nodeId",
        "owner",
        "socket",
        "lifecycle",
        "systemNotices",
        "hooks",
        "dispatchWithoutPacCount",
        "dispatchConversationCount",
        "fetchReceiptHints",
        "dispatchCadence",
        "dispatchState",
        "dispatchOffers",
        "holdRefresh",
        "progressPublish",
        "orphanCollection",
        "ipcRequests",
        "ipcClients",
        "routineCoordinator",
        "logWriter",
        "ipcStats",
        "degradedRedemption",
        "statePersistenceLatency",
    ),
    description="Daemon process identity, runtime subsystems, and IPC cost counters.",
)

_ZENOH_SESSION_SCHEMA = _open_object(
    {
        "state": _STRING,
        "observedAtMs": _NULLABLE_INTEGER,
        "ageMs": _NULLABLE_INTEGER,
        "stale": _BOOLEAN,
        "expired": _BOOLEAN,
        "lastError": _NULLABLE_STRING,
        "refreshQueued": _BOOLEAN,
        "refreshOperationId": _NULLABLE_STRING,
        "refreshState": {
            **_STRING,
            "description": "Refresh settlement state (idle, queued, settled, failed, unknown-expired).",
        },
    },
    (
        "observedAtMs",
        "ageMs",
        "stale",
        "expired",
        "lastError",
        "refreshQueued",
        "refreshOperationId",
        "refreshState",
    ),
    description="Cached Zenoh transport health and coalesced refresh status (CLI doctor).",
)

_ZENOH_ISOLATION_SCHEMA = _open_object(
    {
        "effective": _BOOLEAN,
        "requested": _BOOLEAN,
        "checks": _OPEN_OBJECT,
    },
    ("effective",),
    description="Effective network isolation verdict and supporting checks.",
)

_ZENOH_TRANSPORT_SCHEMA = _open_object(
    {
        "impl": _NULLABLE_STRING,
        "source": _NULLABLE_STRING,
        "zenohVersion": _NULLABLE_STRING,
        "runtime": _NULLABLE_STRING,
    },
    description="Selected Zenoh transport implementation and runtime metadata.",
)

_ZENOH_SCHEMA = _open_object(
    {
        "listen": {
            "type": "array",
            "items": _STRING,
            "description": "Configured Zenoh listen endpoints (CLI doctor, blackbox).",
        },
        "connect": {
            "type": "array",
            "items": _STRING,
            "description": "Configured Zenoh connect endpoints (CLI doctor, blackbox).",
        },
        "transport": _ZENOH_TRANSPORT_SCHEMA,
        "session": _ZENOH_SESSION_SCHEMA,
        "isolated": _BOOLEAN,
        "isolation": _ZENOH_ISOLATION_SCHEMA,
    },
    ("listen", "connect", "session", "isolated", "isolation", "transport"),
    description="Zenoh mesh endpoints, session health, and network isolation state.",
)

_DUPLICATE_INSTANCE_SCHEMA = _open_object(
    {
        "active": _BOOLEAN,
        "meshPeerGenerations": {"type": "array", "items": _JSON},
        "startupRecord": _NULLABLE_OPEN_OBJECT,
        "meshDetectionCoverage": _STRING,
    },
    ("active", "meshPeerGenerations", "startupRecord", "meshDetectionCoverage"),
    description="Duplicate-instance detection state from mesh liveliness and startup guard (CLI doctor).",
)

_MAINTENANCE_SCHEMA = _open_object(
    {
        "stalled": _BOOLEAN,
        "phase": _STRING,
        "stalledSeconds": _NUMBER,
    },
    ("stalled",),
    description="Maintenance loop watchdog status (CLI doctor).",
)

_STORAGE_HEALTH_SCHEMA = _open_object(
    {
        "healthy": _NULLABLE_BOOLEAN,
        "checkedAtMs": _NULLABLE_INTEGER,
        "observedAtMs": _NULLABLE_INTEGER,
        "ageMs": _NULLABLE_INTEGER,
        "stale": _BOOLEAN,
        "lastError": _NULLABLE_STRING,
    },
    ("healthy", "checkedAtMs", "observedAtMs", "ageMs", "stale", "lastError"),
    description="Database heartbeat health snapshot.",
)

_FORWARDING_SCHEMA = _open_object(
    {
        "state": _STRING,
        "failures": _INTEGER,
        "pid": _NULLABLE_INTEGER,
    },
    ("state", "failures", "pid"),
    description="Forwarding sidecar supervisor and dial parity projection (blackbox).",
)

_TAILNET_SCHEMA = _open_object(
    {
        "supported": _BOOLEAN,
        "reason": _NULLABLE_STRING,
        "self": _OPEN_OBJECT,
        "peers": {"type": "array", "items": _JSON},
        "observedAtMs": _NULLABLE_INTEGER,
        "ageMs": _NULLABLE_INTEGER,
        "stale": _BOOLEAN,
        "lastError": _NULLABLE_STRING,
    },
    (
        "supported",
        "reason",
        "self",
        "peers",
        "observedAtMs",
        "ageMs",
        "stale",
        "lastError",
    ),
    description="Tailnet status availability block.",
)

_WORKFLOW_CLEANUP_SCHEMA = _open_object(
    {
        "attention": {"type": "array", "items": _OPEN_OBJECT},
    },
    ("attention",),
    description="Durable terminal-cleanup debt items surfaced to CLI doctor.",
)

_REFRESH_SCHEMA = _open_object(
    {
        "accepted": _BOOLEAN,
        "queued": _BOOLEAN,
        "operationId": _NULLABLE_STRING,
        "coalesced": _BOOLEAN,
        "reason": _STRING,
    },
    ("accepted", "queued", "operationId", "coalesced"),
    description="Conditional refresh admission block emitted when refresh or refreshTailnetStatus is true.",
)

_CONNECTOR_ROW_SCHEMA = _open_object(
    {
        "id": _STRING,
        "runtime": {
            **_STRING,
            "description": "Connector harness runtime name (CLI restart/doctor).",
        },
        "name": {
            **_STRING,
            "description": "Connector actor name (CLI restart).",
        },
        "running": {
            **_BOOLEAN,
            "description": "Whether the managed connector process is running (CLI upgrade).",
        },
        "pid": _NULLABLE_INTEGER,
        "inFlight": {
            **_INTEGER,
            "description": "Active in-flight turn count when reported by runtime (CLI restart).",
        },
        "queueDepth": _INTEGER,
        "restoreStatus": _STRING,
        "workerState": _STRING,
        "blockReason": _NULLABLE_STRING,
        "blockedAtMs": _NULLABLE_INTEGER,
        "blockedAgeMs": _NULLABLE_INTEGER,
    },
    description="Managed harness connector row with optional queueDepth and restore projection fields.",
)

_RESTORE_SCHEMA = _open_object(
    {
        "restoreThresholdMs": _INTEGER,
        "suppressedCount": _INTEGER,
        "oldestIdleAgeMs": _NULLABLE_INTEGER,
        "unknownActivityCount": _INTEGER,
        "blockedCount": _INTEGER,
        "oldestBlockedAgeMs": _NULLABLE_INTEGER,
        "degraded": _BOOLEAN,
        "degradedReason": _STRING,
    },
    (
        "restoreThresholdMs",
        "suppressedCount",
        "oldestIdleAgeMs",
        "unknownActivityCount",
        "blockedCount",
        "oldestBlockedAgeMs",
        "degraded",
    ),
    description="Connector restore suppression and block summary (CLI doctor).",
)

_ADAPTER_ROW_SCHEMA = _open_object(
    {
        "id": _STRING,
        "provider": _STRING,
        "name": {
            **_STRING,
            "description": "Adapter instance name (CLI doctor, blackbox).",
        },
        "status": {
            **_STRING,
            "description": "Adapter runtime status string (CLI doctor, blackbox).",
        },
        "online": _BOOLEAN,
        "configured": _BOOLEAN,
        "desired": _BOOLEAN,
        "processRunning": _BOOLEAN,
        "pid": _NULLABLE_INTEGER,
        "error": _NULLABLE_STRING,
    },
    description="Platform adapter projection row.",
)

_AGENT_ROW_SCHEMA = _open_object(
    {
        "uri": {
            **_STRING,
            "description": "Canonical agent URI (Lark agent directory, blackbox).",
        },
        "actor": {
            **_STRING,
            "description": "Local agent actor name (CLI restart, Lark agent directory).",
        },
        "owner": _STRING,
        "machine": _STRING,
        "preferredHarness": {
            **_NULLABLE_STRING,
            "description": "Configured default harness for the agent (Lark agent directory).",
        },
        "status": {
            **_STRING,
            "description": "Single liveness/restore status verdict (Lark agent directory, blackbox).",
        },
        "displayName": _NULLABLE_STRING,
        "agentId": _NULLABLE_STRING,
        "provider": _NULLABLE_STRING,
        "model": _NULLABLE_STRING,
        "cwd": _NULLABLE_STRING,
        "config": _NULLABLE_OPEN_OBJECT,
        "capabilities": _OPEN_OBJECT,
        "harnessArgs": _OPEN_OBJECT,
        "lastHarness": _NULLABLE_STRING,
        "lastSessionId": _NULLABLE_STRING,
        "createdAtMs": _INTEGER,
        "restoreStatus": _STRING,
        "workerState": _STRING,
        "blockReason": _NULLABLE_STRING,
        "blockedAtMs": _NULLABLE_INTEGER,
        "blockedAgeMs": _NULLABLE_INTEGER,
        "sharedCredentials": {"type": "array", "items": _OPEN_OBJECT},
    },
    ("uri", "actor", "status"),
    description="Listed agent status projection (excludes mobe-user and strips entityToken).",
)

_PENDING_MESSAGE_ROW_SCHEMA = _open_object(
    {
        "messageId": {
            **_STRING,
            "description": "Durable inbox message identifier (blackbox).",
        },
        "deliveryId": {
            **_STRING,
            "description": "Epoch-scoped delivery projection identifier (blackbox).",
        },
        "conversationId": _STRING,
        "from": _STRING,
        "recipient": _STRING,
    },
    ("messageId", "deliveryId", "conversationId", "from", "recipient"),
    description="Node-wide pending inbox message summary.",
)

_HISTORICAL_RECIPIENT_ROW_SCHEMA = _open_object(
    {
        "recipient": _STRING,
        "currentRecipient": _STRING,
        "pending": _INTEGER,
    },
    ("recipient", "currentRecipient", "pending"),
    description="Stranded historical node-id inbox recipient diagnostic row (CLI doctor).",
)

PS_PARAMS_SCHEMA: dict[str, Any] = _open_object(
    {
        "refresh": {
            **_BOOLEAN,
            "description": (
                "When boolean true, enqueue a coalesced daemon-status refresh and "
                "emit the top-level refresh admission block; takes precedence over "
                "refreshTailnetStatus."
            ),
        },
        "refreshTailnetStatus": {
            **_BOOLEAN,
            "description": (
                "Checked only when refresh is not boolean true; when boolean true, "
                "emits the refresh block with TAILNET_STATUS_PRODUCER_UNAVAILABLE."
            ),
        },
        "refreshOperationId": {
            **_STRING,
            "description": (
                "Optional status-refresh operation id queried against zenoh.session "
                "settlement state; non-string values fall back to the latest observation."
            ),
        },
    },
    description=(
        "Handler-owned open parameter mapping for daemon ps; selector precedence "
        "and non-strict value checks remain in app._ipc_ps."
    ),
)

PS_RESULT_SCHEMA: dict[str, Any] = _open_object(
    {
        "refresh": _REFRESH_SCHEMA,
        "daemon": _DAEMON_SCHEMA,
        "zenoh": _ZENOH_SCHEMA,
        "duplicateInstance": _DUPLICATE_INSTANCE_SCHEMA,
        "maintenance": _MAINTENANCE_SCHEMA,
        "storageHealth": _STORAGE_HEALTH_SCHEMA,
        "orphanPersistence": _OPEN_OBJECT,
        "forwarding": _FORWARDING_SCHEMA,
        "tailnet": _TAILNET_SCHEMA,
        "orgNotices": {
            "type": "array",
            "items": _STRING,
            "description": (
                "What the organizations of this device need from its owner, as sentences to show "
                "as they are; absent when there is nothing."
            ),
        },
        "workflowWorkerCleanup": _WORKFLOW_CLEANUP_SCHEMA,
        "pacGc": _OPEN_OBJECT,
        "connectors": {"type": "array", "items": _CONNECTOR_ROW_SCHEMA},
        "restore": _RESTORE_SCHEMA,
        "executionRuntimes": {"type": "array", "items": _JSON},
        "orphanProcesses": {"type": "array", "items": _OPEN_OBJECT},
        "adapters": {"type": "array", "items": _ADAPTER_ROW_SCHEMA},
        "agents": {"type": "array", "items": _AGENT_ROW_SCHEMA},
        "interactiveSessions": {"type": "array", "items": _JSON},
        "pendingMessages": {"type": "array", "items": _PENDING_MESSAGE_ROW_SCHEMA},
        "historicalInboxRecipients": {
            "type": "array",
            "items": _HISTORICAL_RECIPIENT_ROW_SCHEMA,
        },
        "outboxCount": {
            **_INTEGER,
            "description": "Pending durable outbox row count (blackbox).",
        },
        "custodyCount": {
            **_INTEGER,
            "description": "Transferred custody row count (blackbox).",
        },
        "meshNodes": {"type": "array", "items": _STRING},
        "mailboxes": {"type": "array", "items": _STRING},
    },
    (
        "daemon",
        "zenoh",
        "duplicateInstance",
        "maintenance",
        "storageHealth",
        "orphanPersistence",
        "forwarding",
        "tailnet",
        "workflowWorkerCleanup",
        "connectors",
        "restore",
        "executionRuntimes",
        "orphanProcesses",
        "adapters",
        "agents",
        "interactiveSessions",
        "pendingMessages",
        "historicalInboxRecipients",
        "outboxCount",
        "custodyCount",
        "meshNodes",
        "mailboxes",
    ),
    description=(
        "Open composite daemon status projection; documents stable CLI, Lark, "
        "and blackbox fields while admitting additive top-level and nested keys."
    ),
)

PS_SPEC = MethodSpec(
    name="ps",
    owner="daemon.status",
    params_schema=PS_PARAMS_SCHEMA,
    result_schema=PS_RESULT_SCHEMA,
    errors=(
        MethodError(
            ipc_errors.INVALID_ARGUMENT,
            description="IPC envelope or registry rejected non-object params.",
        ),
        MethodError(
            ipc_errors.DAEMON_RESTORING,
            description="The IPC restore gate refused dispatch before restore completed.",
        ),
        MethodError(
            ipc_errors.DAEMON_UNAVAILABLE,
            description="IPC request admission refused dispatch while closing or overloaded.",
        ),
        MethodError(
            ipc_errors.DAEMON_ERROR,
            description="Unexpected internal failure or contract result validation refusal.",
        ),
    ),
    mode="unary",
    mutates=False,
    retry="safe",
    audience=("local-operator",),
    http_exposed=False,
    http_binding=None,
    confirmation="none",
    ipc_param_validation="handler",
    idempotency=IdempotencySpec(mode="safe", scope="read-only-query"),
)


def _handle_ps(
    app: MaintenancePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    """Delegate a copied legacy parameter mapping directly to ``app.ps``."""

    del trusted_message_origin
    return app.ps(dict(params))


PS_BINDING = (PS_SPEC, _handle_ps)
