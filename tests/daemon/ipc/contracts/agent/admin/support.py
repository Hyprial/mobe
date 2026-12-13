"""Producer-shaped results and a focused legacy handler fake for admin specs."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from typing import Any

from mobe.core.domain.cells.kinds.agent.runtime.grants import (
    CapabilityGrant,
    GrantJournalEntry,
)
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
from mobe.core.runtime.agent.home.readiness_checks.model import (
    BLOCKED,
    PASS,
    UNKNOWN,
    ReadinessCheck,
    ReadinessReport,
)

ADMIN_METHODS = (
    "agent.get",
    "agent.readiness",
    "agent.grant",
    "agent.grants",
    "agent.revoke",
    "agent.unblock",
    "agent.restore-policy",
    "agent.restore-threshold",
)

SCOPE = '["user:owner"]'


def params_for(method: str) -> dict[str, Any]:
    params = {
        "agent.get": {"name": "worker"},
        "agent.readiness": {"name": "worker", "role": "developer"},
        "agent.grant": {
            "actor": "worker",
            "grantId": "g-1",
            "capability": "send-to",
            "scope": SCOPE,
            "revision": 1,
        },
        "agent.grants": {"actor": "worker"},
        "agent.revoke": {"actor": "worker", "grantId": "g-1"},
        "agent.unblock": {"name": "worker"},
        "agent.restore-policy": {"name": "worker", "policy": "always"},
        "agent.restore-threshold": {"thresholdMs": 0},
    }
    return deepcopy(params[method])


def agent_row(*, user_agent: bool = False) -> dict[str, Any]:
    actor = USER_AGENT_NAME if user_agent else "worker"
    row = {
        "uri": f"agent:owner:node:{actor}",
        "actor": actor,
        "owner": "owner",
        "machine": "node",
        "cwd": None,
        "config": None,
        "provider": None,
        "model": None,
        "capabilities": {"template": "user"} if user_agent else {},
        "harnessArgs": {},
        "preferredHarness": None,
        "lastHarness": None,
        "lastSessionId": None,
        "createdAtMs": 1,
        "hosted": False,
        "hostedBy": None,
        "status": "stopped",
        "harness": None,
        "runtime": None,
        "sessionId": None,
        "heartbeatAgeSeconds": None,
    }
    if user_agent:
        row.update(userAgent=True, userActor="user:owner")
    return row


def readiness_result(status: str = PASS) -> dict[str, Any]:
    check = ReadinessCheck(
        "home",
        status,
        "synthetic producer-shaped check",
        "fix the declared prerequisite" if status != PASS else None,
    )
    report = ReadinessReport(
        actor="worker",
        harness="claude",
        role="developer",
        mode="agent-home-p2",
        running=False,
        config_revision="revision-1" if status == PASS else None,
        published_revisions=("revision-1",) if status == PASS else (),
        reload_required=False if status == PASS else None,
        identity="owner@example.invalid" if status == PASS else None,
        checks=(check,),
    )
    result = report.to_json()
    result["modeReason"] = "explicit-config"
    return result


def success_result(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "agent.get":
        target = params.get("name")
        user_agent = target in {USER_AGENT_NAME, f"agent:owner:node:{USER_AGENT_NAME}"}
        return {"ok": True, "agent": agent_row(user_agent=user_agent)}
    if method == "agent.readiness":
        return readiness_result()
    if method == "agent.grant":
        grant = CapabilityGrant(
            actor=str(params["actor"]),
            entity_token="entity-1",
            grant_id=str(params["grantId"]),
            capability=str(params["capability"]),
            scope=str(params["scope"]),
            granted_by="user:owner",
            revision=int(params["revision"]),
        )
        return {"ok": True, "grant": grant.to_json()}
    if method == "agent.grants":
        if params.get("audit") is True:
            entry = GrantJournalEntry(
                seq=0,
                at_ms=0,
                actor=str(params["actor"]),
                entity_token="entity-1",
                action="revoke",
                grant_id="g-1",
                capability=None,
                scope=None,
                by="user:owner",
                revision=None,
                note=None,
            )
            return {"ok": True, "journal": [entry.to_json()]}
        grant = CapabilityGrant(
            actor=str(params["actor"]),
            entity_token="entity-1",
            grant_id="g-1",
            capability="send-to",
            scope=SCOPE,
            granted_by="user:owner",
            revision=1,
        )
        return {"ok": True, "grants": [grant.to_json()]}
    if method == "agent.revoke":
        return {"ok": True, "revoked": True}
    if method == "agent.unblock":
        return {"actor": str(params["name"]), "changed": False}
    if method == "agent.restore-policy":
        if params.get("list") is True:
            result = {
                "ok": True,
                "restoreThresholdMs": 43_200_000,
                "agents": {"worker": "always"},
            }
            if params.get("degraded") is True:
                result["degradedReason"] = "cannot read the policy"
            return result
        return {
            "ok": True,
            "actor": str(params["name"]),
            "policy": str(params["policy"]),
            "restoreThresholdMs": 43_200_000,
        }
    if method == "agent.restore-threshold":
        return {"ok": True, "restoreThresholdMs": params["thresholdMs"]}
    raise AssertionError(method)


class LegacyApp:
    def __init__(
        self,
        *,
        result: Any = None,
        error: BaseException | None = None,
        agents: Any = None,
    ) -> None:
        self.result = result
        self.error = error
        self.agents = agents
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def _handle_agent(self, method: str, params: dict[str, Any]) -> Any:
        self.calls.append((method, params))
        if self.error is not None:
            raise self.error
        if callable(self.result):
            return deepcopy(self.result(method, params))
        if self.result is not None:
            return deepcopy(self.result)
        return success_result(method, params)


class UserAgentRegistry:
    def __init__(self) -> None:
        self.record = SimpleNamespace(
            actor=USER_AGENT_NAME,
            capabilities={"template": "user"},
        )

    def get(self, _target: object) -> Any:
        return self.record


__all__ = [
    "ADMIN_METHODS",
    "BLOCKED",
    "PASS",
    "SCOPE",
    "UNKNOWN",
    "LegacyApp",
    "UserAgentRegistry",
    "agent_row",
    "params_for",
    "readiness_result",
    "success_result",
]
