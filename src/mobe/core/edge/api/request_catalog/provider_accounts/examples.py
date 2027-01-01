"""Synthetic examples shared by the published contract and its mock."""

from hashlib import sha256

from mobe.kernel import MethodExample, MethodExampleError, MethodExampleSet, ipc_errors


_REVISION = sha256(b"example-not-a-credential").hexdigest()
_REF = {"provider": "example", "keyId": "sample-key-id"}
_TOGGLE_KEY = {**_REF, "scope": "key", "enabled": False}
_TOGGLE_ENTRY = {"provider": "example", "scope": "provider", "enabled": False}
_SUBSCRIPTION = {"provider": "example-sub", "kind": "subscription"}
_OP = {"operationId": "example-flow"}
_WAITING = {
    **_OP,
    "state": "waiting",
    "verificationUrl": "https://example.test/device",
    "userCode": "AB-CD",
}
_DOWNLOAD = {**_OP, "phase": "downloading", "received": 0, "total": 100241570, "reason": ""}
_EXAMPLES = {
    "impact": (
        {"action": "disable", "provider": "example", "scope": "provider"},
        {
            "action": "disable", "provider": "example", "scope": "provider",
            "lastEnabled": "unknown", "change": "write", "impactVersion": _REVISION,
            "affected": [{"agentId": "example-agent", "member": "Code", "model": "example/demo", "main": False}],
            "possible": [], "complete": True,
        },
    ),
    "tools.inspect": ({"tool": "pi"}, {
        "tool": "pi", "state": "missing", "service": "on-demand", "compatibility": "unknown",
        "version": "", "automatic": False, "platform": "Linux/x86_64",
    }),
    "tools.install": ({"tool": "magpie", "approve": True}, _DOWNLOAD),
    "tools.operation": (_OP, _DOWNLOAD),
    "tools.cancel": (_OP, {**_DOWNLOAD, "phase": "canceled"}),
    "models": (
        {"harness": "pi"},
        {"models": [
            {"kind": "group", "id": "group/work", "name": "Work"},
            {"kind": "model", "id": "example/demo", "name": "Demo", "context": 8192,
             "provider": "example", "label": "Example API", "icon": "deepseek-color"},
        ]},
    ),
    "update": (
        {"provider": "example", "action": "save", "expectedRevision": _REVISION,
         "settings": {"mode": "selected", "models": ["demo"], "fallback": [], "unlisted": False}},
        {"provider": "example", "action": "save"},
    ),
    "list": (
        {},
        {
            "providers": [
                {
                    "provider": "example",
                    "icon": "deepseek-color",
                    "enabled": True,
                    "keys": [{"keyId": "sample-key-id", "enabled": True}],
                    "accounts": [],
                }
            ]
        },
    ),
    "catalog": (
        {},
        {
            "choices": [
                {
                    "provider": "example",
                    "label": "Example API",
                    "kind": "api-key",
                },
                {**_SUBSCRIPTION, "label": "Example Subscription"},
            ],
            "capabilities": [
                {
                    "provider": "example",
                    "canImportKey": True,
                    "canAddAccount": False,
                    "canSetEnabled": True,
                    "keys": [
                        {
                            "keyId": "sample-key-id",
                            "canRemove": True,
                            "canSetEnabled": True,
                        }
                    ],
                    "accounts": [],
                },
                {
                    "provider": "example-managed",
                    "canImportKey": False,
                    "canAddAccount": False,
                    "canSetEnabled": False,
                    "keys": [
                        {
                            "keyId": "managed-key-id",
                            "canRemove": False,
                            "canSetEnabled": False,
                        }
                    ],
                    "accounts": [],
                },
            ],
        },
    ),
    "login": ({"provider": "example", "kind": "subscription"}, _WAITING),
    "logout": (_REF, {**_REF, "state": "removed"}),
    "login.status": (_OP, _WAITING),
    "login.cancel": (_OP, {**_OP, "accepted": True}),
    "login.callback": (
        {**_OP, "callbackUrl": "https://example.test/callback"},
        {**_OP, "state": "done"},
    ),
    "setEnabled": (_TOGGLE_ENTRY, _TOGGLE_ENTRY),
}


def examples(action, params, result):
    cases = [
        MethodExample(
            "accepted", "success", "Local operator request.", params, result=result
        ),
        MethodExample(
            "invalid",
            "invalid-params",
            "Unexpected parameter.",
            {"extra": True},
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT, "Unexpected parameter."
            ),
        ),
        MethodExample(
            "unavailable",
            "domain-error",
            "Account service unavailable.",
            params,
            error=MethodExampleError(
                ipc_errors.SERVICE_UNAVAILABLE, "Model account service unavailable.",
                {"reason": "gateway-timeout"},
            ),
        ),
    ]
    if action in ("list", "catalog", "models"):
        cases.append(MethodExample(
            "offline", "domain-error", "An automatic read cannot start a stopped gateway.",
            {**params, "connectOnly": True},
            error=MethodExampleError(
                ipc_errors.SERVICE_UNAVAILABLE, "Model account service unavailable.",
                {"reason": "gateway-offline"},
            ),
        ))
    if action == "list":
        cases.append(MethodExample(
            "connected", "success", "Read accounts from the running gateway.",
            {"connectOnly": True}, result=result,
        ))
    if action == "tools.inspect":
        cases.append(MethodExample(
            "magpie-unregistered", "success", "Magpie is installed without a user service.",
            {"tool": "magpie"},
            result={**result, "tool": "magpie", "state": "installed", "service": "unregistered",
                    "version": "0.1.6569"},
        ))
        for tool in ("codex", "claude"):
            cases.append(MethodExample(
                tool, "success", "Inspect the selected command-line tool.", {"tool": tool},
                result={**result, "tool": tool, "state": "installed",
                        "version": "0.174.0" if tool == "codex" else "2.0.0"},
            ))
    if action == "models":
        cases.append(MethodExample(
            "partial", "success", "Malformed directory rows were skipped.", params,
            result={**result, "partial": True},
        ))
        for harness in ("codex", "claude"):
            cases.append(MethodExample(
                harness, "success", "Read models after gateway consent.", {"harness": harness},
                result=result,
            ))
        for harness in ("codex", "claude", "pi", "jev"):
            cases.append(MethodExample(
                f"connected-{harness}", "success", "Read models from the running gateway.",
                {"harness": harness, "connectOnly": True}, result=result,
            ))
    cases.append(
        MethodExample(
            "denied",
            "domain-error",
            "Only an admitted local operator may access accounts.",
            params,
            error=MethodExampleError(
                ipc_errors.LOCAL_OPERATOR_REQUIRED, "Operator required."
            ),
        )
    )
    if action == "catalog":
        cases.append(
            MethodExample(
                "directory", "success", "Read the local model directory for display.",
                {"includeDirectory": True},
                result={
                    **result,
                    "directory": {
                        "providers": [{
                            "provider": "example", "name": "Example API", "subscription": False,
                            "ready": True, "hasKey": True, "mode": "selected", "unlisted": False,
                            "revision": _REVISION, "selected": ["demo"], "canEditModels": True,
                            "models": [{
                                "id": "demo", "name": "Demo", "on": True, "context": 8192,
                                "images": False, "imageOverride": False,
                                "efforts": ["low", "high"], "selectedEfforts": ["low", "high"],
                            }],
                            "fallback": ["group/work"],
                        }],
                        "presets": [{
                            "provider": "example", "name": "Example API", "category": "vendor",
                            "added": True, "icon": "deepseek-color",
                        }],
                        "groups": [{"id": "group/work", "name": "Work"}],
                    },
                },
            )
        )
        cases.append(MethodExample(
            "connected-directory", "success", "Read the directory from the running gateway.",
            {"includeDirectory": True, "connectOnly": True}, result=cases[-1].result,
        ))
    if action == "login":
        cases.append(
            MethodExample(
                "catalog-subscription", "success",
                "Start sign-in for the subscription offered by the directory.",
                _SUBSCRIPTION, _WAITING,
            )
        )
    if action == "update":
        cases.append(MethodExample(
            "remove", "success", "Remove one confirmed entry.",
            {"provider": "example", "action": "remove", "expectedRevision": _REVISION, "confirm": True},
            result={"provider": "example", "action": "remove"},
        ))
    if action in ("impact", "catalog", "login", "logout", "setEnabled", "update"):
        cases.append(
            MethodExample(
                "ledger-unavailable",
                "domain-error",
                "Local grant ownership cannot be determined.",
                params,
                error=MethodExampleError(
                    ipc_errors.PROVIDER_STORE_UNAVAILABLE,
                    "The local grant ledger could not be read.",
                    {"reason": "grant-ledger-unreadable"},
                ),
            )
        )
    if action in ("login", "logout", "setEnabled"):
        cases.append(
            MethodExample(
                "managed",
                "domain-error",
                "Managed or ambiguous grant entries cannot be changed directly.",
                params,
                error=MethodExampleError(
                    ipc_errors.MODEL_CONFIGURATION_CONFLICT,
                    "This entry is managed by a service grant and cannot be changed directly.",
                ),
            )
        )
    if action in ("setEnabled", "logout"):
        operation = _TOGGLE_KEY if action == "setEnabled" else _REF
        confirmed = {**operation, "impactVersion": _REVISION}
        cases.append(MethodExample(
            "preview-stale", "domain-error", "Review a changed target before committing.",
            confirmed, error=MethodExampleError(ipc_errors.PREVIEW_STALE, "The impact changed."),
        ))
    if action == "setEnabled":
        cases.extend(
            (
                MethodExample(
                    "key-disabled",
                    "success",
                    "Disable a single API key.",
                    _TOGGLE_KEY,
                    result=_TOGGLE_KEY,
                ),
                MethodExample(
                    "last-key",
                    "domain-error",
                    "Cannot disable the last active key in use.",
                    _TOGGLE_KEY,
                    error=MethodExampleError(
                        ipc_errors.MODEL_CONFIGURATION_CONFLICT,
                        "Enable another key before disabling or removing the last key in use.",
                    ),
                ),
                MethodExample(
                    "unsupported",
                    "domain-error",
                    "This Magpie has no way to change the enabled state from mobe.",
                    params,
                    error=MethodExampleError(
                        ipc_errors.UNSUPPORTED_CAPABILITY,
                        "This version of Magpie does not support this change in mobe. "
                        "Update Magpie, or make the change in Magpie.",
                    ),
                ),
                MethodExample(
                    "missing",
                    "domain-error",
                    "Target entry or key does not exist.",
                    _TOGGLE_KEY,
                    error=MethodExampleError(
                        ipc_errors.TARGET_NOT_FOUND,
                        "The requested entry, account, key or login does not exist.",
                    ),
                ),
                MethodExample(
                    "unknown-outcome",
                    "domain-error",
                    "Switch outcome could not be confirmed on re-read.",
                    _TOGGLE_KEY,
                    error=MethodExampleError(
                        ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
                        "The change did not succeed or could not be confirmed. Check it in Magpie and make it there, "
                        "or update Magpie and try again.",
                    ),
                ),
            )
        )
    if action == "list":
        cases.append(
            MethodExample(
                "empty",
                "empty",
                "No providers configured.",
                {},
                result={"providers": []},
                reason="The catalog can be empty.",
            )
        )
    elif action == "models":
        cases.append(
            MethodExample(
                "empty", "empty", "No selectable models.", params, result={"models": []},
                reason="The gateway may have no compatible models.",
            )
        )
    elif action == "catalog":
        cases.append(
            MethodExample(
                "empty",
                "empty",
                "No choices or configured entries.",
                {},
                result={"choices": [], "capabilities": []},
                reason="The gateway can report no choices or configured entries.",
            )
        )
    return MethodExampleSet(
        "user.provider." + action,
        cases=tuple(cases),
        empty_not_applicable=None
        if action in ("list", "catalog", "models")
        else "A successful operation has a receipt.",
    )


EXAMPLES = tuple(
    examples(action, params, result) for action, (params, result) in _EXAMPLES.items()
)
