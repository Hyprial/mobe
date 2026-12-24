"""Contract examples for Agent organization listing."""

from mobe.kernel import MethodExample, MethodExampleError, MethodExampleSet, ipc_errors

_AGENT_ID = "a." + "a" * 26
_SPACE_ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
_OTHER_SPACE = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeef"
_PARAMS = {"name": "release-bot"}
_CHANGE = {**_PARAMS, "org": _SPACE_ID}
_ROW = {"org": "Build team", "spaceId": _SPACE_ID}
_INVALID = MethodExample(
    "missing-name", "invalid-params", "An Agent selector is required.", {},
    error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "Missing required parameter 'name'."),
)

_LIST = MethodExampleSet(
    "agent.org.list",
    (
        _INVALID,
        MethodExample(
            "joined-organizations", "success", "Report the local listing preferences for joined organizations.",
            _PARAMS, result={"agentId": _AGENT_ID, "orgs": [{**_ROW, "listed": True}]},
        ),
        MethodExample(
            "no-organizations", "empty", "The owner has no joined organizations.",
            _PARAMS, result={"agentId": _AGENT_ID, "orgs": []},
            reason="A local Agent can exist before its owner joins an organization.",
        ),
        MethodExample(
            "agent-unknown", "domain-error", "No Agent matches the selector.", {"name": "missing"},
            error=MethodExampleError(ipc_errors.AGENT_NOT_FOUND, "Agent 'missing' was not found."),
        ),
        MethodExample(
            "agent-on-another-device", "domain-error", "Direct the owner to the device with the Agent.", _PARAMS,
            error=MethodExampleError(
                ipc_errors.AGENT_NOT_ON_THIS_DEVICE,
                "Agent 'release-bot' is on device 'other-device'. Run this command on that device.",
                {"deviceId": "other-device"},
            ),
        ),
    ),
)


def _change(action: str, listed: bool) -> MethodExampleSet:
    result = {"agentId": _AGENT_ID, **_ROW, "listed": listed}
    return MethodExampleSet(
        f"agent.org.{action}",
        (
            _INVALID,
            MethodExample(
                "saved", "success", "The local setting was saved and will be published asynchronously.",
                _CHANGE, result={**result, "changed": True},
            ),
            MethodExample(
                "already-set", "success", "A repeat finds the requested preference already set.",
                {**_PARAMS, "org": _ROW["org"]}, result={**result, "changed": False},
            ),
            MethodExample(
                "ambiguous-name", "domain-error", "Select one of the matching organizations by spaceId.",
                {**_PARAMS, "org": "Build team"}, error=MethodExampleError(
                    ipc_errors.INVALID_ARGUMENT, "Organization name 'Build team' is ambiguous.",
                    {"candidates": [_SPACE_ID, _OTHER_SPACE]},
                ),
            ),
            MethodExample(
                "not-joined", "domain-error", "The owner has no active membership for that organization.",
                {**_PARAMS, "org": "Other team"}, error=MethodExampleError(
                    ipc_errors.ORG_SPACE_NOT_JOINED, "Organization membership is not active.",
                ),
            ),
            MethodExample(
                "pending-adoption", "domain-error", "The Agent's transferred settings still await adoption.",
                _CHANGE, error=MethodExampleError(
                    ipc_errors.SERVICE_UNAVAILABLE, "Carried Agent settings are awaiting adoption.", {"retryable": True},
                ),
            ),
        ),
        empty_not_applicable="A preference change always reports the organization and whether the setting changed.",
    )


EXAMPLES = (_LIST, _change("remove", False), _change("add", True))
