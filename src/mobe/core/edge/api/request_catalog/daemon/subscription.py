"""The stream transport owns the connection. Unary dispatch must never start it.

``agents`` (#1543, design §A.3) is an opt-in hint frame: a subscriber receives it
only after asking with ``params.agents`` on a transport that can call ``agent.list``,
so a decoder that predates it (an older GUI bundle, the mobile app) never sees one.
``groups`` (design group-list-notice-2026-12-23) is the same for the caller's group list
in ``conversations.list``, asked for separately with ``params.groups``.
"""

from mobe.kernel import (
    DaemonRequestError, HttpBinding, IdentityBinding, MethodError, MethodExample,
    MethodExampleError, MethodExampleSet, MethodSpec, ipc_errors,
)

from ..conversations.group_schema import DOCUMENT_ID_PATTERN

_TEXT = {"type": "string", "minLength": 1}
_DOCUMENT = {"type": "string", "pattern": DOCUMENT_ID_PATTERN}
_PHASES = ["bootstrap", "restoring", "serving", "reconciled"]


def _frame(kind, **extra):
    fields = {
        "type": {"type": "string", "const": kind},
        "seq": {"type": "integer", "minimum": 1, "maximum": 9007199254740991},
        "epoch": _TEXT,
        "phase": {"type": "string", "enum": _PHASES},
        **extra,
    }
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


_FRAMES = [
    _frame("reset", reason={"type": "string", "enum": ["open", "gap", "overflow", "resync", "expiry"]}),
    _frame("catalog"),
    _frame("history", conversationId=_DOCUMENT, version=_TEXT),
    _frame("agents"),
    _frame("groups"),
]
_FIELDS = {key: schema for frame in _FRAMES for key, schema in frame["properties"].items()}
_FIELDS["type"] = {"type": "string", "enum": ["reset", "catalog", "history", "agents", "groups"]}

SUBSCRIPTION = MethodSpec(
    name="daemon.subscribe", owner="daemon.catalog", mode="server-stream", http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("local-owner-user-selector", "from")),
    params_schema={
        "type": "object", "additionalProperties": False,
        "properties": {
            "from": {**_TEXT, "x-mobe-http-forbidden": True},
            "conversationId": _DOCUMENT,
            "directPeer": {**_TEXT, "pattern": r"^user:u\.(?:ou_[0-9a-f]{16,64}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})$"},
            "agents": {"type": "boolean", "default": False},
            "groups": {"type": "boolean", "default": False},
        },
        "not": {"type": "object", "required": ["conversationId", "directPeer"]},
    },
    result_schema={"type": "object", "properties": _FIELDS, "additionalProperties": False, "oneOf": _FRAMES},
    errors=tuple(MethodError(code) for code in (
        ipc_errors.INVALID_ARGUMENT, ipc_errors.DAEMON_NOT_READY, ipc_errors.DAEMON_UNAVAILABLE,
        ipc_errors.CONVERSATION_NOT_FOUND, ipc_errors.CONVERSATION_NOT_MEMBER,
        ipc_errors.SENDER_NOT_AUTHENTICATED,
    )),
)


def _reject_unary(app, params, *, trusted_message_origin=None):
    raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "subscription requires a dedicated server stream")


SUBSCRIPTION_BINDING = (SUBSCRIPTION, _reject_unary)
_STATE = {"epoch": "example-epoch", "phase": "serving"}
_SCOPE = {"conversationId": "c.conversationoneaaaaaaaaaaa"}
SUBSCRIPTION_EXAMPLES = MethodExampleSet(
    method=SUBSCRIPTION.name,
    cases=(
        MethodExample("open", "success", "Reconcile after registration", {},
                      {**_STATE, "type": "reset", "seq": 1, "reason": "open"}),
        MethodExample("history", "success", "Read the current document", _SCOPE,
                      {**_STATE, "type": "history", "seq": 2, **_SCOPE, "version": "v2"}),
        MethodExample("agents", "success", "Reread the agent directory", {"agents": True},
                      {**_STATE, "type": "agents", "seq": 2}),
        MethodExample("groups", "success", "Reread the conversation list", {"groups": True},
                      {**_STATE, "type": "groups", "seq": 2}),
        MethodExample("catalog", "success", "Check the pinned catalog", _SCOPE,
                      {**_STATE, "type": "catalog", "seq": 3, "phase": "reconciled"}),
        MethodExample("invalid", "invalid-params", "Invalid document scope", {"conversationId": ""},
                      error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "invalid document scope")),
        MethodExample("unavailable", "domain-error", "Subscription capacity exhausted", {},
                      error=MethodExampleError(ipc_errors.DAEMON_UNAVAILABLE, "stream unavailable")),
    ),
    empty_not_applicable="A successful subscription always starts with reset.",
)
