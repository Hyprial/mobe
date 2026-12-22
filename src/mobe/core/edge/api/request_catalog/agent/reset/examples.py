"""Synthetic reset examples: the main Agent ``mobe`` returns to no harness."""

from mobe.kernel import MethodExample, MethodExampleError, MethodExampleSet, ipc_errors

from .specs import CLEARED, KEPT

_ACTOR = "agent:example:host:mobe"
_PREVIEW = {"ok": True, "actor": _ACTOR, "agent": "mobe", "displayName": "My-Mobe", "main": True,
            "operationId": "example-reset-operation", "expiresAt": 4102444800000,
            "summary": "Stop this Agent and clear its harness, model and launch settings. "
                       "Its address, name, memory, conversations and groups are kept.",
            "running": True, "clears": list(CLEARED), "removedMembers": ["mobe-codex"], "keeps": list(KEPT)}
_EXECUTE = {"ok": True, "reset": True, "actor": _ACTOR, "agent": "mobe", "displayName": "My-Mobe", "main": True,
            "stopped": [_ACTOR], "cleared": list(CLEARED), "removedMembers": ["mobe-codex"], "kept": list(KEPT)}
_ORDINARY = {**_PREVIEW, "actor": "agent:example:host:worker", "agent": "worker", "displayName": None, "main": False,
             "running": False, "clears": [item for item in CLEARED if not item.startswith("custom")],
             "removedMembers": [], "keeps": [item for item in KEPT if item not in ("adapters", "main")]}
EXAMPLES = (
    MethodExampleSet(method="agent.reset.preview", empty_not_applicable="A target is required; a missing Agent is refused.", cases=(
        MethodExample(name="ready", kind="success", description="Review what reset clears and keeps before confirming.", params={"name": "mobe"}, result=_PREVIEW),
        MethodExample(name="ready-by-agent-id", kind="success", description="The same preview requested by the agentId agent.list reports.", params={"name": "a.mobe" + "a" * 22}, result=_PREVIEW),
        MethodExample(name="ready-ordinary", kind="success", description="An ordinary Agent without a display name, a platform, custom tool rules or extra harness members.", params={"name": "worker"}, result=_ORDINARY),
        MethodExample(name="missing-name", kind="invalid-params", description="A target is required.", params={}, error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "Target required.")),
        MethodExample(name="missing-agent", kind="domain-error", description="The target no longer exists.", params={"name": "missing"}, error=MethodExampleError(ipc_errors.AGENT_NOT_FOUND, "Agent missing.")),
        MethodExample(name="user-agent", kind="domain-error", description="The owner's user agent is never administered.", params={"name": "mobe-user"}, error=MethodExampleError(ipc_errors.USER_AGENT_IMMUTABLE, "The user agent is never reset.")),
    )),
    MethodExampleSet(method="agent.reset", empty_not_applicable="Confirmation must identify an existing preview operation.", cases=(
        MethodExample(name="reset", kind="success", description="Confirmed reset completed; the Agent has no harness.", params={"operationId": _PREVIEW["operationId"]}, result=_EXECUTE),
        MethodExample(name="name-refused", kind="invalid-params", description="Direct name execution is refused.", params={"name": "mobe"}, error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "Preview required.")),
        MethodExample(name="stale", kind="domain-error", description="The Agent changed after the preview; preview again.", params={"operationId": "stale"}, error=MethodExampleError(ipc_errors.PREVIEW_STALE, "Preview again.")),
        MethodExample(name="workspace-refused", kind="domain-error", description="The Agent's workspace is not private; nothing was changed and the same operationId works after the fix.", params={"operationId": "workspace-not-private"}, error=MethodExampleError(ipc_errors.AGENT_HOME_ACCESS_FAILED, "Agent reset was refused and nothing was changed: the Agent's workspace is not a private directory of this account; the daemon log has the details. Fix it, then reset again")),
    )),
)
