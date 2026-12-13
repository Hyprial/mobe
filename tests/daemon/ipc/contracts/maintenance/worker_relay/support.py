"""Shared builders, fixtures, and recording doubles for worker.channel.request tests."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.kernel import ipc_errors

RELAY_METHOD = "worker.channel.request"
ENVELOPE_FIELDS = frozenset({"actor", "sessionRef", "daemonEpoch", "request"})

DEFAULT_ACTOR = "agent:op:node-1:alice"
OTHER_ACTOR = "agent:op:node-1:bob"
DEFAULT_SESSION = "session-1"
DEFAULT_EPOCH = "epoch-1"

EXPECTED_ALLOWED_METHODS: dict[str, frozenset[str]] = {
    "identity.whoami": frozenset(),
    "routine.plan": frozenset({"yaml", "label"}),
    "agent.grant.check": frozenset({"scenario"}),
    "agent.grant.visibility": frozenset({"scenario"}),
    "targets": frozenset({"kind"}),
    "message.pending.list": frozenset({"fetched"}),
    "message.pending.batch": frozenset({"cursor", "afterCursor"}),
    "progress.list": frozenset({"deliveryId", "sinceSeq"}),
    "message.send": frozenset({"to", "message", "summary"}),
    "message.reply": frozenset(
        {"messageId", "message", "summary", "mentions", "noMention"}
    ),
    "message.ack": frozenset({"messageId"}),
    "message.read_body": frozenset({"messageId"}),
    "message.settle_hint": frozenset({"messageId"}),
    "workflow.complete": frozenset(
        {"graphId", "nodeId", "requestId", "reasonRef", "outputText"}
    ),
    "workflow.fail": frozenset(
        {"graphId", "nodeId", "requestId", "reasonRef", "outputText"}
    ),
}

RELAY_OWN_ERRORS = frozenset(
    {
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.INVALID_REQUEST,
        ipc_errors.METHOD_NOT_FOUND,
        ipc_errors.CALLER_NOT_AUTHORIZED,
        ipc_errors.STALE_SESSION,
        ipc_errors.SESSION_SUPERSEDED,
        ipc_errors.DAEMON_RESTORING,
        ipc_errors.DAEMON_ERROR,
    }
)

REACHABLE_INNER_ERRORS = frozenset(
    {
        ipc_errors.AGENT_ADDRESS_RETIRED,
        ipc_errors.AMBIGUOUS_TARGET,
        ipc_errors.CONVERSATION_NOT_FOUND,
        ipc_errors.CONVERSATION_NOT_MEMBER,
        ipc_errors.DAEMON_UNAVAILABLE,
        ipc_errors.DISPATCH_ROLE_MISMATCH,
        ipc_errors.ENFORCEMENT_ERROR,
        ipc_errors.ENFORCEMENT_SCOPE_INVALID,
        ipc_errors.INBOX_BATCH_SPILL_UNAVAILABLE,
        ipc_errors.INVALID_AGENT_NAME,
        ipc_errors.INVALID_SESSION_SOURCE,
        ipc_errors.MESSAGE_BODY_UNAVAILABLE,
        ipc_errors.MESSAGE_REPLY_RESOURCES_UNSUPPORTED,
        ipc_errors.MESSAGE_REPLY_UNAVAILABLE,
        ipc_errors.ROUTINE_SCHEMA_ERROR,
        ipc_errors.SENDER_NOT_AUTHENTICATED,
        ipc_errors.SENDER_UNRESOLVED,
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
        ipc_errors.SUMMARY_REQUIRED,
        ipc_errors.TARGET_IS_NODE,
        ipc_errors.TARGET_NOT_AUTHORIZED,
        ipc_errors.TARGET_UNRESOLVED,
        ipc_errors.UNSUPPORTED_TARGET,
        ipc_errors.USER_DELIVERY_FAILED,
        ipc_errors.USER_DELIVERY_TIMEOUT,
        ipc_errors.USER_DELIVERY_UNAVAILABLE,
        ipc_errors.VISIBILITY_ERROR,
        ipc_errors.VISIBILITY_SCOPE_INVALID,
        ipc_errors.WORKFLOW_UNAVAILABLE,
    }
)

DISALLOWED_INNER_METHODS = (
    RELAY_METHOD,
    "ping",
    "shutdown",
    "daemon.catalog",
    "agent.list",
    "agent.cell.get",
    "agent.cell.update",
    "agent.harness-args.set",
    "agent.tui.attach",
    "agent.member.carrier.hello",
    "agent.member.turn.started",
    "agent.member.turn.ended",
    "agent.member.turn.refresh",
    "message.pending.wait",
    "message.query",
    "message.member_delivery.retry",
    "orgfs.read",
    "userKey.sign",
    "adapter.register",
    "routine.add",
    "routine.remove",
    "routine.set",
    "workflow.start",
    "workflow.cancel",
    "down",
    "ps",
    "autoupdate.trigger",
    "unknown.method",
)

MINIMAL_ROUTINE_YAML = (
    "version: 1\n"
    "name: worker-plan\n"
    "schedule: {interval: 15m}\n"
    "source: {kind: taskwarrior, filter: '+ready'}\n"
    "policy:\n"
    "  routes: [{tag: 'route:self', target: 'self'}]\n"
    "  default: escalate\n"
    "  task_template: '{{task.description}}'\n"
    "limits: {max_in_flight: 3, circuit_breaker: {window_runs: 5, escalate_ratio: 1.0, action: 'pause+alarm'}}\n"
    "on_task_timeout: {action: escalate, escalate_to: 'user:op'}\n"
)

MINIMAL_CHECK_SCENARIO: dict[str, Any] = {
    "caller": "user:visitor",
    "hosted": True,
    "unverified": False,
    "capability": "tool-surface",
    "resource": "shell",
    "scope": [],
    "revision": 1,
    "write": False,
}

MINIMAL_VISIBILITY_SCENARIO: dict[str, Any] = {
    "caller": None,
    "hosted": False,
    "unverified": False,
    "seeActors": None,
    "sendTo": None,
    "targets": ["user:other"],
}


def inner_frame(
    method: str = "identity.whoami",
    params: dict[str, Any] | None = None,
    *,
    request_id: Any = "req-1",
    version: Any = 1,
) -> dict[str, Any]:
    """Build one inner worker IPC request frame."""

    document: dict[str, Any] = {
        "version": version,
        "id": request_id,
        "method": method,
        "params": {} if params is None else params,
    }
    return document


def envelope(
    inner: Any,
    *,
    actor: Any = DEFAULT_ACTOR,
    session_ref: Any = DEFAULT_SESSION,
    daemon_epoch: Any = DEFAULT_EPOCH,
) -> dict[str, Any]:
    """Build one worker.channel.request outer parameter envelope."""

    return {
        "actor": actor,
        "sessionRef": session_ref,
        "daemonEpoch": daemon_epoch,
        "request": inner,
    }


def wire_request(
    method: str,
    params: Any = None,
    *,
    request_id: Any = "wire-1",
    version: Any = 1,
) -> bytes:
    """Serialize one version-1 newline-delimited daemon IPC request line."""

    payload: dict[str, Any] = {
        "version": version,
        "id": request_id,
        "method": method,
    }
    if params is not None:
        payload["params"] = params
    return json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"


def send_response(
    app: Any,
    method: str,
    params: Any = None,
    *,
    request_id: Any = "wire-1",
) -> dict[str, Any]:
    """Execute one request through DaemonApplication._response."""

    return app._response(
        wire_request(method, {} if params is None else params, request_id=request_id)
    )


def expected_send_idempotency_key(
    actor: str,
    session_ref: str,
    daemon_epoch: str,
    request_id: str,
) -> str:
    """Compute the deterministic worker-channel idempotency key for message.send."""

    encoded = json.dumps(
        [actor, session_ref, daemon_epoch, request_id],
        separators=(",", ":"),
    )
    return str(uuid5(NAMESPACE_URL, "worker-channel:" + encoded))


def sample_inner_params(method: str) -> dict[str, Any]:
    """Return representative allowed inner parameters for one worker method."""

    values: dict[str, dict[str, Any]] = {
        "identity.whoami": {},
        "routine.plan": {"yaml": MINIMAL_ROUTINE_YAML, "label": "routine.yaml"},
        "agent.grant.check": {"scenario": deepcopy(MINIMAL_CHECK_SCENARIO)},
        "agent.grant.visibility": {"scenario": deepcopy(MINIMAL_VISIBILITY_SCENARIO)},
        "targets": {"kind": "agent"},
        "message.pending.list": {"fetched": False},
        "message.pending.batch": {"afterCursor": "cursor-1"},
        "progress.list": {"deliveryId": "delivery-1", "sinceSeq": 0},
        "message.send": {
            "to": [OTHER_ACTOR],
            "summary": "status update",
            "message": "hello from worker",
        },
        "message.reply": {
            "messageId": "message-1",
            "summary": "reply summary",
            "message": "reply body",
            "mentions": [],
            "noMention": False,
        },
        "message.ack": {"messageId": "message-1"},
        "message.read_body": {"messageId": "message-1"},
        "message.settle_hint": {"messageId": "message-1"},
        "workflow.complete": {
            "graphId": "graph-1",
            "nodeId": "node-1",
            "requestId": "req-wf-1",
            "reasonRef": "done",
            "outputText": "completed output",
        },
        "workflow.fail": {
            "graphId": "graph-1",
            "nodeId": "node-1",
            "requestId": "req-wf-2",
            "reasonRef": "blocked",
            "outputText": "failure detail",
        },
    }
    return deepcopy(values[method])


def sample_inner_result(method: str) -> dict[str, Any]:
    """Return a producer-shaped legal result object for one allowed worker method."""

    values: dict[str, dict[str, Any]] = {
        "identity.whoami": {
            "ok": True,
            "actor": DEFAULT_ACTOR,
            "sessionRef": DEFAULT_SESSION,
            "nodeId": "node-1",
            "sessionRegistered": True,
            "daemonEpoch": DEFAULT_EPOCH,
        },
        "routine.plan": {
            "plan": {"name": "worker-plan", "everySeconds": 900},
        },
        "agent.grant.check": {
            "allowed": False,
            "reason": "denied",
            "capability": "tool-surface",
            "entryPoint": "direct",
            "caller": "user:visitor",
            "resource": "shell",
            "revision": 1,
            "entryPoints": [],
        },
        "agent.grant.visibility": {
            "caller": "user:op",
            "hosted": False,
            "verified": False,
            "decisions": [],
            "visible": [],
        },
        "targets": {
            "targets": [{"actor": OTHER_ACTOR, "kind": "agent", "online": True}],
        },
        "message.pending.list": {
            "ok": True,
            "messages": [],
            "daemonEpoch": DEFAULT_EPOCH,
        },
        "message.pending.batch": {
            "ok": True,
            "schemaVersion": 1,
            "format": "inbox-batch-v1",
            "cursor": "cursor-2",
            "daemonEpoch": DEFAULT_EPOCH,
            "actor": DEFAULT_ACTOR,
            "itemCount": 0,
            "totalBodyBytes": 0,
            "inlineLimitBytes": 65536,
            "items": [],
            "delivery": {"mode": "inline", "text": ""},
        },
        "progress.list": {
            "ok": True,
            "events": [],
            "daemonEpoch": DEFAULT_EPOCH,
        },
        "message.send": {
            "ok": True,
            "actingPrincipal": DEFAULT_ACTOR,
            "operationId": "op-1",
            "conversationId": "conv-1",
            "deliveries": [],
            "messageId": "msg-1",
            "queued": False,
        },
        "message.reply": {
            "ok": True,
            "messageId": "message-1",
            "replyMessageId": "reply-1",
            "replied": True,
            "acknowledged": True,
            "queued": False,
        },
        "message.ack": {
            "ok": True,
            "messageId": "message-1",
            "acknowledged": True,
        },
        "message.read_body": {
            "ok": True,
            "messageId": "message-1",
            "conversationId": "conv-1",
            "from": OTHER_ACTOR,
            "to": DEFAULT_ACTOR,
            "intent": "request",
            "summary": "summary",
            "message": "durable body",
            "bodyBytes": 12,
            "origin": {"via": "session"},
            "pending": True,
            "fetched": True,
        },
        "message.settle_hint": {
            "ok": True,
            "messageId": "message-1",
            "hint": "ack",
            "pending": True,
        },
        "workflow.complete": {
            "ok": True,
            "event": "completed",
            "actingPrincipal": DEFAULT_ACTOR,
        },
        "workflow.fail": {
            "ok": True,
            "event": "failed",
            "actingPrincipal": DEFAULT_ACTOR,
        },
    }
    return deepcopy(values[method])


class _ReadyFlag:
    def __init__(self, ready: bool = True) -> None:
        self._ready = ready

    def is_set(self) -> bool:
        return self._ready

    def set(self) -> None:
        self._ready = True

    def clear(self) -> None:
        self._ready = False


InnerCallback = Callable[[str, dict[str, Any], str | None], Any]


class RelayProxyApp(_IpcDispatchMixin):
    """Minimal in-process dispatch host with a benign inner callback."""

    def __init__(
        self,
        *,
        actor: str = DEFAULT_ACTOR,
        session_ref: str | None = DEFAULT_SESSION,
        epoch: str = DEFAULT_EPOCH,
        fenced_actor: str | None = None,
        fence_error: BaseException | None = None,
        inner_callback: InnerCallback | None = None,
        restore_done: bool = True,
    ) -> None:
        self.expected_actor = actor
        self.session_ref = session_ref
        self.epoch = epoch
        self.fenced_actor = actor if fenced_actor is None else fenced_actor
        self.fence_error = fence_error
        self.inner_callback = inner_callback
        self._restore_done = _ReadyFlag(restore_done)
        self._inbox = object()
        self._harnesses = object()
        self._presence = object()
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []
        self.fence_calls: list[tuple[str, dict[str, Any]]] = []

    def _worker_session_ref(self, actor: str) -> str | None:
        if actor == self.expected_actor:
            return self.session_ref
        return None

    def _fence_interactive_session(
        self, actor: str, params: dict[str, Any]
    ) -> str:
        self.fence_calls.append((actor, dict(params)))
        if self.fence_error is not None:
            raise self.fence_error
        return self.fenced_actor

    def handle(
        self,
        method: str,
        params: dict[str, Any],
        *,
        _trusted_message_origin: str | None = None,
    ) -> Any:
        if method == RELAY_METHOD:
            return super().handle(
                method, params, _trusted_message_origin=_trusted_message_origin
            )
        self.calls.append((method, dict(params), _trusted_message_origin))
        if self.inner_callback is not None:
            return self.inner_callback(method, dict(params), _trusted_message_origin)
        return sample_inner_result(method)


__all__ = [
    "DEFAULT_ACTOR",
    "DEFAULT_EPOCH",
    "DEFAULT_SESSION",
    "DISALLOWED_INNER_METHODS",
    "ENVELOPE_FIELDS",
    "EXPECTED_ALLOWED_METHODS",
    "MINIMAL_CHECK_SCENARIO",
    "MINIMAL_ROUTINE_YAML",
    "MINIMAL_VISIBILITY_SCENARIO",
    "OTHER_ACTOR",
    "REACHABLE_INNER_ERRORS",
    "RELAY_METHOD",
    "RELAY_OWN_ERRORS",
    "RelayProxyApp",
    "envelope",
    "expected_send_idempotency_key",
    "inner_frame",
    "sample_inner_params",
    "sample_inner_result",
    "send_response",
    "wire_request",
]
