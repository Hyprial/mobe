"""Synthetic examples shared by the published contract and its mock."""

from mobe.kernel import MethodExample, MethodExampleError, MethodExampleSet, ipc_errors


_REF = {"provider": "example", "keyId": "sample-key-id"}
_OP = {"operationId": "example-flow"}
_WAITING = {
    **_OP,
    "state": "waiting",
    "verificationUrl": "https://example.test/device",
    "userCode": "AB-CD",
}
_EXAMPLES = {
    "list": (
        {},
        {
            "providers": [
                {
                    "provider": "example",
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
                {
                    "provider": "example-sub",
                    "label": "Example Subscription",
                    "kind": "subscription",
                },
            ],
            "capabilities": [
                {
                    "provider": "example",
                    "canImportKey": True,
                    "canAddAccount": False,
                    "canSetEnabled": False,
                    "keys": [
                        {
                            "keyId": "sample-key-id",
                            "canRemove": True,
                            "canSetEnabled": False,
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
                ipc_errors.SERVICE_UNAVAILABLE, "Model account service unavailable."
            ),
        ),
    ]
    cases.append(
        MethodExample(
            "denied",
            "domain-error",
            "Only an admitted local operator may access accounts.",
            params,
            error=MethodExampleError(
                ipc_errors.CALLER_NOT_AUTHORIZED, "Operator required."
            ),
        )
    )
    if action in ("catalog", "login", "logout"):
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
    if action in ("login", "logout"):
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
        if action in ("list", "catalog")
        else "A successful operation has a receipt.",
    )


EXAMPLES = tuple(
    examples(action, params, result) for action, (params, result) in _EXAMPLES.items()
)
