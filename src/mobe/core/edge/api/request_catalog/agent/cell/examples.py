"""Canonical examples for ``agent.cell.get`` and ``agent.cell.update`` (I6-3)."""

from __future__ import annotations

from mobe.kernel import (
    MethodExample,
    MethodExampleError,
    MethodExampleSet,
    ipc_errors,
)

from .specs import AGENT_CELL_GET, AGENT_CELL_UPDATE

_AGENT_NAME = "worker"
_CELL_ID = "c.example000000000000000001"

_CELL_SNIPPET = {
    "cellId": _CELL_ID,
    "revision": 7,
    "members": [{"ref": _AGENT_NAME, "role": "harness"}],
    "params": {
        "cell.entry": _AGENT_NAME,
        "cell.members": {_AGENT_NAME: {"kind": "claude"}},
    },
}

_TWO_HARNESS_CELL = {
    "cellId": "c.example000000000000000002",
    "revision": 3,
    "members": [
        {"ref": "pair-claude", "role": "harness"},
        {"ref": "pair-codex", "role": "harness"},
    ],
    "params": {
        "cell.members": {"pair-claude": {"kind": "claude"}, "pair-codex": {"kind": "codex"}},
    },
}

_MAIN_NO_HARNESS_CELL = {
    "cellId": "c.example000000000000000003",
    "revision": 1,
    "members": [{"ref": "agent:acme:node-1:mobe", "role": "harness"}],
    "params": {},
}

CELL_EXAMPLES = (
    MethodExampleSet(
        method=AGENT_CELL_GET,
        empty_not_applicable="An existing agent always has a cell snippet; missing agents are refused.",
        cases=(
            MethodExample(
                name="active-cell",
                kind="success",
                description="Read an active agent cell document fragment and actor snapshot.",
                params={"name": _AGENT_NAME},
                result={"ok": True, "cell": _CELL_SNIPPET, "snapshot": None},
            ),
            MethodExample(
                name="active-cell-by-agent-id",
                kind="success",
                description=(
                    "The same agent read by its agentId (as agent.list reports it), "
                    "the form a client navigates by after agent.create."
                ),
                params={"name": "a.worker" + "a" * 20},
                result={"ok": True, "cell": _CELL_SNIPPET, "snapshot": None},
            ),
            MethodExample(
                name="two-harnesses-no-entry",
                kind="success",
                description=(
                    "Two harness members and no cell.entry: the Agent cannot start "
                    "until one member is chosen as its entry."
                ),
                params={"name": "pair"},
                result={"ok": True, "cell": _TWO_HARNESS_CELL, "snapshot": None},
            ),
            MethodExample(
                name="two-harnesses-no-entry-by-agent-id",
                kind="success",
                description="The two-harnesses-no-entry cell read by the agentId agent.list reports.",
                params={"name": "a.pair" + "a" * 22},
                result={"ok": True, "cell": _TWO_HARNESS_CELL, "snapshot": None},
            ),
            MethodExample(
                name="main-agent-no-harness",
                kind="success",
                description=(
                    "The main Agent mobe as created and after agent.reset: one harness "
                    "member named by its address with no kind or model, no cell.entry."
                ),
                params={"name": "mobe"},
                result={"ok": True, "cell": _MAIN_NO_HARNESS_CELL, "snapshot": None},
            ),
            MethodExample(
                name="main-agent-no-harness-by-agent-id",
                kind="success",
                description="The main-agent-no-harness cell read by the agentId agent.list reports.",
                params={"name": "a.mobe" + "a" * 22},
                result={"ok": True, "cell": _MAIN_NO_HARNESS_CELL, "snapshot": None},
            ),
            MethodExample(
                name="missing-name",
                kind="invalid-params",
                description="Agent name is required.",
                params={},
                error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "name is required"),
            ),
            MethodExample(
                name="unknown-agent",
                kind="domain-error",
                description="The requested agent is not registered on this machine.",
                params={"name": "missing"},
                error=MethodExampleError(ipc_errors.AGENT_NOT_FOUND, "agent not found"),
            ),
        ),
    ),
    MethodExampleSet(
        method=AGENT_CELL_UPDATE,
        empty_not_applicable="A cell update either commits a revision or fails validation/CAS.",
        cases=(
            MethodExample(
                name="cas-updated",
                kind="success",
                description=(
                    "Update cell members and params with matching expectedRevision; "
                    "the update also sets the agent's responsibility."
                ),
                params={
                    "name": _AGENT_NAME,
                    "expectedRevision": 7,
                    "members": [{"ref": _AGENT_NAME, "role": "harness"}],
                    "params": {
                        "cell.entry": _AGENT_NAME,
                        "cell.members": {_AGENT_NAME: {"kind": "codex"}},
                        "responsibility": "Reviews release pull requests and reports failing gates.",
                    },
                },
                result={
                    "ok": True,
                    "cellId": _CELL_ID,
                    "revision": 8,
                    "appliedRevision": 7,
                    "state": "active",
                },
            ),
            MethodExample(
                name="missing-expected-revision",
                kind="invalid-params",
                description="expectedRevision is required for every CAS cell update.",
                params={"name": _AGENT_NAME, "members": [], "params": {}},
                error=MethodExampleError(
                    ipc_errors.INVALID_ARGUMENT, "expectedRevision is required"
                ),
            ),
            MethodExample(
                name="responsibility-too-long",
                kind="invalid-params",
                description="A responsibility longer than 500 characters is refused.",
                params={
                    "name": _AGENT_NAME,
                    "expectedRevision": 7,
                    "params": {"responsibility": "Reviews releases and reports failing gates. " * 12},
                },
                error=MethodExampleError(
                    ipc_errors.INVALID_ARGUMENT,
                    "agent.cell.update params do not match the declared schema at params/responsibility",
                ),
            ),
            MethodExample(
                name="revision-conflict",
                kind="domain-error",
                description="Stale expectedRevision is refused with expected and current revisions.",
                params={
                    "name": _AGENT_NAME,
                    "expectedRevision": 6,
                    "members": [{"ref": _AGENT_NAME, "role": "harness"}],
                },
                error=MethodExampleError(
                    ipc_errors.INVALID_ARGUMENT,
                    "cell revision conflict: expected 6, current 7",
                    data={"expected": 6, "current": 7},
                ),
            ),
        ),
    ),
)

__all__ = ["CELL_EXAMPLES"]
