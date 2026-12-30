"""Daemon requests for the operator's model service accounts.

A model account failure with no specific error code answers
``SERVICE_UNAVAILABLE`` with ``data.reason`` from a closed list, so the GUI can
say what failed. Every failure also writes one warning to the daemon log with
fixed fields only: the action, the answered code, that reason and the gateway
HTTP status. Parameters, secrets and exception text never reach the log or the
reply.
"""

from functools import partial

from mobe.kernel import (
    DaemonRequestError,
    HttpBinding,
    IdentityBinding,
    MethodError,
    MethodSpec,
    ipc_errors,
)
from mobe.core.runtime.ports import ModelProviderError


def obj(properties, required=None):
    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
        "required": list(properties if required is None else required),
    }


def items(schema):
    return {"type": "array", "items": schema}


NAME = {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"}
TEXT = {"type": "string", "minLength": 1, "maxLength": 512}
SECRET = {
    "type": "string",
    "minLength": 1,
    "maxLength": 16384,
    "writeOnly": True,
    "not": {"type": "string", "pattern": "[\\r\\n]"},
}
FLAG = {"type": "boolean"}
CONNECT_ONLY = {"type": "boolean", "const": True}
REVISION = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
MODEL_MODE = {"enum": ["all", "selected", "usage", "best", "free"]}
ICON = {"type": "string", "pattern": "^[a-z0-9][a-z0-9-]{0,63}$"}
KEY = obj({"keyId": TEXT, "enabled": FLAG})
ACCOUNT = obj({"accountId": TEXT, "enabled": FLAG})
PROVIDER = obj(
    {
        "provider": NAME,
        "icon": ICON,
        "enabled": FLAG,
        "keys": items(KEY),
        "accounts": items(ACCOUNT),
    },
    ["provider", "enabled", "keys", "accounts"],
)
CHOICE = obj(
    {
        "provider": NAME,
        "label": TEXT,
        "kind": {"enum": ["api-key", "subscription"]},
    }
)
KEY_CAPABILITY = obj({"keyId": TEXT, "canRemove": FLAG, "canSetEnabled": FLAG})
ACCOUNT_CAPABILITY = obj({"accountId": TEXT, "canRemove": FLAG, "canSetEnabled": FLAG})
CAPABILITY = obj(
    {
        "provider": NAME,
        "canImportKey": FLAG,
        "canAddAccount": FLAG,
        "canSetEnabled": FLAG,
        "keys": items(KEY_CAPABILITY),
        "accounts": items(ACCOUNT_CAPABILITY),
    }
)
WINDOW = {"type": "integer", "minimum": 1, "maximum": 2**53 - 1}
MODEL_FIELDS = {"id": TEXT, "name": TEXT, "context": WINDOW, "output": WINDOW}
PICKER = obj({
    "harness": {"enum": ["claude", "codex", "pi", "jev"]},
    "connectOnly": CONNECT_ONLY,
}, ["harness"])
MODEL_CHOICE = obj(
    {
        **MODEL_FIELDS,
        "id": {"type": "string", "minLength": 1, "maxLength": 641},
        "kind": {"enum": ["model", "group"]},
        "provider": NAME,
        "label": TEXT,
        "icon": ICON,
    },
    ["id", "name", "kind"],
)
MODEL_CHOICES = obj({"models": items(MODEL_CHOICE), "partial": {"const": True}}, ["models"])
DIRECTORY_MODEL = obj(
    {
        **MODEL_FIELDS, "on": FLAG, "images": FLAG, "noAPI": FLAG, "efforts": items(NAME),
        "defaultName": TEXT, "imageOverride": FLAG, "selectedEfforts": items(NAME), "unknownEfforts": FLAG,
    },
    ["id", "name", "on"],
)
DIRECTORY_PROVIDER = obj(
    {
        "provider": NAME,
        "name": TEXT,
        "host": TEXT,
        "subscription": FLAG,
        "ready": FLAG,
        "keyOptional": FLAG,
        "hasKey": FLAG,
        "mode": MODEL_MODE,
        "revision": REVISION,
        "canEditModels": FLAG,
        "selected": items(TEXT),
        "listOff": FLAG,
        "unlisted": FLAG,
        "protocols": items({"enum": ["chat", "responses", "anthropic", "gemini", "decide"]}),
        "models": items(DIRECTORY_MODEL),
        "fallback": items(TEXT),
    },
    ["provider", "name", "subscription"],
)
DIRECTORY_PRESET = obj(
    {
        "provider": NAME,
        "name": TEXT,
        "icon": ICON,
        "category": {"enum": ["vendor", "relay", "local", "remote", "partner"]},
        "added": FLAG,
    },
    ["provider", "name"],
)
DIRECTORY = obj(
    {
        "providers": items(DIRECTORY_PROVIDER),
        "presets": items(DIRECTORY_PRESET),
        "groups": items(obj(MODEL_FIELDS, ["id", "name"])),
    },
    ["providers", "presets"],
)
CATALOG = obj(
    {"choices": items(CHOICE), "capabilities": items(CAPABILITY), "directory": DIRECTORY},
    ["choices", "capabilities"],
)
OP = obj({"operationId": NAME})
STATUS = obj(
    {
        "operationId": NAME,
        "waitSeconds": {
            "type": "number",
            "minimum": 0,
            "maximum": 900,
            "x-mobe-http-forbidden": True,
            "description": (
                "Local IPC only. Park the read for up to this many seconds. It"
                " answers at a terminal state, when verificationUrl or userCode"
                " differs from the start of this wait, or when the wait runs out;"
                " a client that disconnects ends it. Omitted or 0 reads once."
            ),
        },
    },
    ["operationId"],
)
FLOW = obj(
    {
        "operationId": NAME,
        "state": {"enum": ["installing", "waiting", "done", "failed", "canceled"]},
        "verificationUrl": {"type": "string"},
        "userCode": TEXT,
    },
    ["operationId", "state"],
)
LOGIN = obj(
    {"provider": NAME, "kind": {"enum": ["api-key", "subscription"]}, "secret": SECRET, "new": FLAG},
    ["provider", "kind"],
)
LOGIN["oneOf"] = [
    {
        "type": "object",
        "properties": {"kind": {"const": "api-key"}},
        "required": ["secret"],
    },
    {
        "type": "object",
        "properties": {"kind": {"const": "subscription"}},
        "not": {"type": "object", "anyOf": [{"type": "object", "required": [key]} for key in ("secret", "new")]},
    },
]
TARGET = obj({"provider": NAME, "accountId": TEXT, "keyId": TEXT}, ["provider"])
TARGET["oneOf"] = [
    {"type": "object", "required": ["accountId"]},
    {"type": "object", "required": ["keyId"]},
]
READY = obj({"provider": NAME, "state": {"const": "ready"}})
REMOVED = {
    **TARGET,
    "properties": {**TARGET["properties"], "state": {"const": "removed"}},
    "required": ["provider", "state"],
}
SET_ENABLED = obj(
    {
        "provider": NAME,
        "scope": {"enum": ["provider", "key"]},
        "enabled": FLAG,
        "keyId": TEXT,
    },
    ["provider", "scope", "enabled"],
)
SET_ENABLED["oneOf"] = [
    {
        "type": "object",
        "properties": {"scope": {"const": "provider"}},
        "not": {"type": "object", "required": ["keyId"]},
    },
    {
        "type": "object",
        "properties": {"scope": {"const": "key"}},
        "required": ["keyId"],
    },
]
UPDATE_RESULT = obj({"provider": NAME, "action": {"enum": ["save", "remove", "create"]}})
MODEL_PREFERENCE = obj(
    {
        "id": TEXT, "name": {"type": "string", "maxLength": 512},
        "images": FLAG, "resetImages": {"const": True}, "efforts": items(NAME),
        "output": {**WINDOW, "maximum": 2**31 - 1},
    },
    ["id"],
)
UPDATE = obj(
    {
        **UPDATE_RESULT["properties"],
        "expectedRevision": REVISION,
        "custom": obj({
            "label": TEXT, "baseUrl": TEXT, "models": items(TEXT),
            "protocol": {"enum": ["chat", "responses", "anthropic", "gemini", "decide"]},
        }),
        "secret": SECRET,
        "settings": obj(
            {
                "mode": MODEL_MODE, "models": items(TEXT), "unlisted": FLAG, "fallback": items(TEXT),
                "windows": items(obj({"id": TEXT, "tokens": {**WINDOW, "maximum": 2**31 - 1}})),
                "preferences": items(MODEL_PREFERENCE),
            },
            ["mode", "models", "unlisted", "fallback"],
        ),
        "confirm": {"const": True},
    },
    ["provider", "action"],
)
UPDATE["oneOf"] = [
    {
        "type": "object", "properties": {"action": {"const": action}},
        "required": required,
        "not": {"type": "object", "anyOf": [{"type": "object", "required": [field]} for field in forbidden]},
    }
    for action, required, forbidden in (
        ("remove", ["expectedRevision", "confirm"], ["settings", "custom", "secret"]),
        ("save", ["expectedRevision", "settings"], ["confirm", "custom", "secret"]),
        ("create", ["custom"], ["settings", "confirm", "expectedRevision"]),
    )
]
TOOL = {"enum": ["magpie", "codex", "claude", "pi", "agy"]}
INSPECTION = obj({
    "tool": TOOL, "state": {"enum": ["missing", "installed", "failed"]},
    "service": {"enum": ["unknown", "stopped", "running", "unregistered", "on-demand"]},
    "compatibility": {"enum": ["supported", "unknown", "unsupported"]},
    "version": {"type": "string"}, "automatic": FLAG, "platform": TEXT,
})
INSTALL = obj({
    "operationId": NAME,
    "phase": {"enum": ["starting", "downloading", "verifying", "publishing", "installed", "failed", "canceled"]},
    "received": {"type": "integer", "minimum": 0},
    "total": {"type": "integer", "minimum": 0},
    "reason": {"enum": ["", "integrity", "destination", "download", "slow", "disk", "space", "server"]},
})
IMPACT_FIELDS = {
    "action": {"enum": ["disable", "logout"]},
    "provider": NAME, "scope": {"enum": ["provider", "key", "account"]},
    "keyId": TEXT, "accountId": TEXT,
}
IMPACT_MEMBER = {"agentId": TEXT, "member": TEXT, "model": TEXT, "main": FLAG}
IMPACT_RESULT = obj({
    **IMPACT_FIELDS,
    "change": {"enum": ["none", "write"]},
    "refusal": {"enum": ["managed-account", "change-unsupported"]},
    "lastEnabled": {"enum": ["yes", "no", "unknown"]},
    "impactVersion": REVISION,
    "affected": items(obj(IMPACT_MEMBER)),
    "possible": items(obj({
        **IMPACT_MEMBER,
        "reason": {"enum": ["credential-changed", "routing", "shared-login", "already-unavailable", "unknown"]},
    })),
    "complete": FLAG,
}, ["action", "provider", "scope", "change", "lastEnabled", "impactVersion", "affected", "possible", "complete"])
def _with_version(schema):
    return {**schema, "properties": {**schema["properties"], "impactVersion": REVISION}}


def _with_after(schema):
    return {
        **schema,
        "properties": {
            **schema["properties"], "unavailable": items(obj(IMPACT_MEMBER)), "impactAfter": {"const": "unknown"},
        },
        "not": {"type": "object", "required": ["unavailable", "impactAfter"]},
    }


METHODS = {
    "user.provider.impact": (obj(IMPACT_FIELDS, ["action", "provider", "scope"]), IMPACT_RESULT),
    "user.provider.tools.inspect": (obj({"tool": TOOL}), INSPECTION),
    "user.provider.tools.install": (obj({"tool": {"const": "magpie"}, "approve": {"const": True}}), INSTALL),
    "user.provider.tools.operation": (OP, INSTALL),
    "user.provider.tools.cancel": (OP, INSTALL),
    "user.provider.models": (PICKER, MODEL_CHOICES),
    "user.provider.update": (UPDATE, UPDATE_RESULT),
    "user.provider.list": (
        obj({"provider": NAME, "connectOnly": CONNECT_ONLY}, []),
        obj({"providers": items(PROVIDER)}),
    ),
    "user.provider.catalog": (obj({"includeDirectory": FLAG, "connectOnly": CONNECT_ONLY}, []), CATALOG),
    "user.provider.login": (
        LOGIN,
        {
            **obj(
                {
                    **FLOW["properties"],
                    **READY["properties"],
                    "state": {"type": "string"},
                },
                ["state"],
            ),
            "oneOf": [READY, FLOW],
        },
    ),
    "user.provider.logout": (_with_version(TARGET), _with_after(REMOVED)),
    "user.provider.login.status": (STATUS, FLOW),
    "user.provider.login.cancel": (OP, obj({"operationId": NAME, "accepted": {"const": True}})),
    "user.provider.login.callback": (obj({"operationId": NAME, "callbackUrl": SECRET}), FLOW),
    "user.provider.setEnabled": (_with_version(SET_ENABLED), _with_after(SET_ENABLED)),
}
_ERRORS = {
    "unknown_preset": (ipc_errors.TARGET_NOT_FOUND, "No matching gateway preset or configured account service."),
    "already_configured": (ipc_errors.MODEL_CONFIGURATION_CONFLICT, "This ID is already configured."),
    "target_not_found": (
        ipc_errors.TARGET_NOT_FOUND,
        "The requested entry, account, key or login does not exist.",
    ),
    "last_key_in_use": (
        ipc_errors.MODEL_CONFIGURATION_CONFLICT,
        "Enable another key before disabling or removing the last key in use.",
    ),
    "managed_provider": (
        ipc_errors.MODEL_CONFIGURATION_CONFLICT,
        "This entry is managed by a service grant and cannot be changed directly.",
    ),
    "account_discovery_disabled": (
        ipc_errors.MODEL_AUTH_UNAVAILABLE,
        "Enable subscription account discovery in the model gateway.",
    ),
    "outcome_unknown": (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
        "The operation outcome could not be confirmed.",
    ),
    "invalid_key": (ipc_errors.INVALID_ARGUMENT, "Supply exactly one API key."),
    "request_refused": (
        ipc_errors.MODEL_UPSTREAM_ERROR,
        "The model service refused the request.",
    ),
}
_LEDGER_ACTIONS = frozenset({"impact", "catalog", "login", "logout", "setEnabled", "update"})
_LEDGER_UNAVAILABLE = MethodError(
    ipc_errors.PROVIDER_STORE_UNAVAILABLE,
    data_schema=obj({"reason": {"type": "string", "const": "grant-ledger-unreadable"}}),
    description="The local grant ledger could not be read.",
)
_CHANGE_ERRORS = {
    "change_unsupported": (
        ipc_errors.UNSUPPORTED_CAPABILITY,
        "This version of Magpie does not support this change in mobe. "
        "Update Magpie, or make the change in Magpie.",
    ),
    "outcome_unknown": (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
        "The change did not succeed or could not be confirmed. Check it in Magpie and make it there, "
        "or update Magpie and try again.",
    ),
}
_UPDATE_ERRORS = {
    **_CHANGE_ERRORS,
    "edit_unavailable": (ipc_errors.UNSUPPORTED_CAPABILITY, "This entry cannot be edited safely."),
    "stale_directory": (ipc_errors.MODEL_CONFIGURATION_CONFLICT, "The directory changed. Read it again."),
    "invalid_target": (ipc_errors.INVALID_ARGUMENT, "The supplied model selection is invalid."),
}
_CALLBACK_ERRORS = {
    "local_signin_only": (
        ipc_errors.MODEL_CONFIGURATION_CONFLICT,
        "Finish the Claude sign-in on the computer that runs Magpie: magpie accounts add claude",
    ),
    "unknown_signin": (
        ipc_errors.TARGET_NOT_FOUND,
        "Magpie does not say whose sign-in this is. Start the sign-in again, or sign in from a terminal.",
    ),
}
_PREVIEW_ERRORS = {
    "preview_stale": (ipc_errors.PREVIEW_STALE, "The impact changed. Review it again before confirming."),
    "invalid_target": (ipc_errors.INVALID_ARGUMENT, "Select one supported target for this operation."),
}
_ACTION_ERRORS = {
    "logout": _PREVIEW_ERRORS,
    "setEnabled": {**_CHANGE_ERRORS, **_PREVIEW_ERRORS}, "update": _UPDATE_ERRORS, "login.callback": _CALLBACK_ERRORS,
    "impact": {"invalid_target": (ipc_errors.INVALID_ARGUMENT, "Invalid account impact target.")},
}
_UNAVAILABLE = (
    ipc_errors.SERVICE_UNAVAILABLE,
    "The model account service is unavailable.",
)
_REASONS = frozenset({
    "authorization_rejected", "gateway_address", "gateway_discovery", "gateway_identity",
    "gateway_offline", "gateway_response", "management_unavailable", "private_state_invalid",
    "private_state_unavailable", "service_manager_unavailable", "service_missing", "service_unavailable",
})
_DETAILS = {
    "timeout": "gateway-timeout",
    "directory_shape": "directory-invalid",
    "directory_file_error": "directory-file-error",
}
UNAVAILABLE_REASONS = tuple(sorted(
    {reason.replace("_", "-") for reason in _REASONS} | set(_DETAILS.values()) | {"unknown"}
))
_UNAVAILABLE_ERROR = MethodError(
    ipc_errors.SERVICE_UNAVAILABLE,
    data_schema=obj({"reason": {"enum": list(UNAVAILABLE_REASONS)}}),
    description="The model account service is unavailable; data.reason names the failed step.",
)


def _wire_reason(error):
    detail = _DETAILS.get(getattr(error, "detail", None))
    if error.reason == "gateway_response" and detail is not None:
        return detail
    return error.reason.replace("_", "-") if error.reason in _REASONS else "unknown"


def _record(accounts, event, **fields):
    record = getattr(accounts, "record", None)
    if callable(record):
        record(event, **fields)


def handle(action, app, params, *, trusted_message_origin=None):
    from ..model import admit

    admit(app, params, trusted_message_origin=trusted_message_origin)
    if action.startswith("tools."):
        manager = app.device_tools
        try:
            if action == "tools.inspect":
                return manager.inspect(params["tool"])
            if action == "tools.install":
                return manager.start_tool_download(tool=params["tool"], approve=params["approve"])
            if action == "tools.operation":
                return manager.operation(params["operationId"])
            if action == "tools.cancel":
                return manager.cancel(params["operationId"])
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Unknown tool operation.")
        except ModelProviderError as error:
            if error.reason == "tool_approval_required":
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Explicit approval required.") from error
            message = ("Installation receipt unavailable." if error.reason == "tool_receipt_unavailable"
                       else "Installation unavailable.")
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, message) from error
    for name in ("secret", "callbackUrl"):
        if name in params:
            try:
                length = len(params[name].encode("utf-8"))
            except UnicodeEncodeError:
                length = 0
            if not 1 <= length <= 16384:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "Write-only input must fit in 16384 UTF-8 bytes.",
                )
    accounts = app.provider_accounts
    read_options = {"connect_only": True} if params.get("connectOnly") else {}
    data = None
    try:
        if action == "impact":
            return accounts.impact(app.model_impact_members, **params)
        if action == "models":
            result = accounts.model_choices(params["harness"], **read_options)
            if result.get("partial"):
                _record(accounts, "provider.models.partial", harness=params["harness"], count=len(result["models"]))
            return result
        if action == "update":
            return accounts.update_entry(**params)
        if action == "list":
            return accounts.list_accounts(params.get("provider"), **read_options)
        if action == "catalog":
            if params.get("includeDirectory"):
                read_options["include_directory"] = True
            return accounts.catalog(**read_options)
        if action in ("logout", "setEnabled") and "impactVersion" in params:
            return accounts.apply_impact(app.model_impact_members, action, **params)
        if action == "logout":
            return accounts.logout(**params)
        if action == "setEnabled":
            return accounts.set_enabled(**params)
        if action == "login":
            if params["kind"] == "api-key":
                return accounts.import_key(params["provider"], params["secret"], new=params.get("new", False))
            return accounts.begin(params["provider"])
        operation = params["operationId"]
        if action == "login.callback":
            return accounts.callback(operation, params["callbackUrl"])
        if action == "login.cancel":
            return accounts.cancel(operation)
        return accounts.status(operation, wait_seconds=params.get("waitSeconds", 0))
    except ModelProviderError as error:
        mapping = {**_ERRORS, **_ACTION_ERRORS.get(action, {})}
        if action in _LEDGER_ACTIONS and error.reason == "grant_ledger_unreadable":
            code = _LEDGER_UNAVAILABLE.code
            message = _LEDGER_UNAVAILABLE.description
            data = {"reason": "grant-ledger-unreadable"}
        elif error.reason in mapping:
            code, message = mapping[error.reason]
        else:
            code, message = _UNAVAILABLE
            message = error.guidance or message
            data = {"reason": _wire_reason(error)}
        reason = data["reason"] if data else error.reason.replace("_", "-")
        status = error.gateway_status if type(error.gateway_status) is int else None
        _record(accounts, "provider.request.failed", action=action, code=code, reason=reason, gatewayStatus=status)
    except DaemonRequestError:
        raise
    except Exception as error:
        code, message = ipc_errors.DAEMON_ERROR, "Model account operation failed."
        _record(accounts, "provider.request.failed", action=action, code=code, reason="unknown",
                causeType=type(error).__name__)
    raise DaemonRequestError(code, message, data)


def binding(name, schemas):
    action = name.removeprefix("user.provider.")
    read = action in ("impact", "list", "catalog", "models", "login.status", "tools.inspect", "tools.operation")
    mapped = (*_ERRORS.values(), *_ACTION_ERRORS.get(action, {}).values())
    errors = {code for code, _ in (*mapped, _UNAVAILABLE)} | {
        ipc_errors.LOCAL_OPERATOR_REQUIRED, ipc_errors.DAEMON_ERROR
    }
    declared = [
        _UNAVAILABLE_ERROR if code == _UNAVAILABLE_ERROR.code else MethodError(code)
        for code in sorted(errors)
    ]
    if action in _LEDGER_ACTIONS:
        declared.append(_LEDGER_UNAVAILABLE)
    return MethodSpec(
        name=name,
        owner="daemon.provider-accounts",
        params_schema=schemas[0],
        result_schema=schemas[1],
        errors=tuple(declared),
        mode="unary",
        mutates=not read,
        retry="safe" if read else "never",
        audience=("local-operator",),
        http_exposed=True,
        http_binding=HttpBinding(IdentityBinding("none")),
    ), partial(handle, action)


BINDINGS = tuple(binding(name, schemas) for name, schemas in METHODS.items())
