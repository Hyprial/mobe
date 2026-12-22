"""Producer-shaped fixtures for config rebind and home migration declarations."""

from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mobe.core.domain.cells.kinds.agent.config_rebind import ConfigRebindError
from mobe.core.domain.cells.kinds.agent.config_rebind.service import run_config_rebind
from mobe.core.domain.cells.kinds.agent.migration._base import (
    AgentHomeMigrationError,
    MigrationPhase,
    MigrationRecord,
)
from mobe.core.domain.cells.kinds.agent.migration.actor import MigrationFailure
from mobe.core.domain.cells.kinds.agent.registry import Agent
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
from mobe.core.runtime.agent.home.config import AgentConfig
from mobe.core.runtime.agent.home.provisioner import HomeReceipt
from mobe.kernel import harden_private_path

MIGRATION_METHODS = (
    "agent.config.rebind",
    "agent.migrate.preflight",
    "agent.migrate.execute",
    "agent.migrate.rollback",
)
HOME_MIGRATION_METHODS = MIGRATION_METHODS[1:]
MIGRATION_PHASES = tuple(phase.value for phase in MigrationPhase)


def params_for(method: str) -> dict[str, Any]:
    params = {
        "agent.config.rebind": {
            "name": "worker",
            "source": "/tmp/legacy-rebind-source",
            "dryRun": True,
        },
        "agent.migrate.preflight": {
            "agent": "worker",
            "manifest": {"legacy": True},
        },
        "agent.migrate.execute": {"agent": "worker", "migrationId": "migration-1"},
        "agent.migrate.rollback": {
            "agent": "worker",
            "migrationId": "migration-1",
            "authorizationWindow": {"legacy": True},
        },
    }
    return deepcopy(params[method])


def preflight_result() -> dict[str, Any]:
    return {
        "ok": True,
        "agent": "agent:owner:node:worker",
        "migrationId": "migration-1",
        "planDigest": "a" * 64,
        "createdAtMs": 1_000,
        "persisted": True,
    }


def migration_record(phase: str = "complete") -> dict[str, Any]:
    failed = phase in {"failed", "rollback-failed"}
    record = MigrationRecord(
        migration_id="migration-1",
        plan_digest="b" * 64,
        actor="worker",
        phase=MigrationPhase(phase),
        started_at_ms=1_000,
        updated_at_ms=2_000,
        deadline_ms=3_000,
        next_responsible="user:owner",
        failure_phase="stage" if failed else None,
        failure_category="io" if failed else None,
    )
    return record.to_json()


def migration_result(phase: str = "complete") -> dict[str, Any]:
    return {"ok": True, "migration": migration_record(phase)}


def _private_tree(root: Path, relative: str, body: bytes) -> None:
    root.mkdir(mode=0o700)
    harden_private_path(root, mode=0o700)
    target = root / relative
    directory = root
    for part in target.parent.relative_to(root).parts:
        directory /= part
        directory.mkdir(mode=0o700)
        harden_private_path(directory, mode=0o700)
    with target.open("xb") as stream:
        stream.write(body)
    harden_private_path(target, mode=0o600)


class _DryRunOwner:
    def __init__(self, agent: Agent, receipt: HomeReceipt) -> None:
        self.agent = agent
        self.receipt = receipt

    def require(self, actor: str) -> Agent:
        return self.agent

    def home_receipt(
        self,
        actor: str,
        *,
        require_ready: bool = True,
        validate_mirror: bool = True,
    ) -> HomeReceipt:
        return self.receipt

    def bind_config_quiescent(
        self,
        actor: str,
        *,
        config: AgentConfig,
        expected_current_config_digest: str,
    ) -> tuple[Agent, dict[str, Any]]:
        raise AssertionError("a dry run must not bind configuration")

    def quiescence(self, actor: str) -> dict[str, Any]:
        return {
            "quiescent": True,
            "desired": False,
            "runtime": False,
            "desiredStateReadable": True,
            "desiredRows": [],
            "supervisorRunning": False,
            "activeRuntimeLaunch": False,
            "destroyReserved": False,
            "binding": None,
            "proofSource": "test-owner",
        }


def dry_run_rebind_result(root: Path) -> dict[str, Any]:
    old_source = root / "old-config"
    source = root / "new-config"
    home = root / "agent-home"
    _private_tree(old_source, "native/pi/AGENTS.md", b"before\n")
    _private_tree(source, "native/pi/AGENTS.md", b"after\n")
    agent = Agent(
        uri="agent:owner:node:worker",
        actor="worker",
        owner="owner",
        machine="node",
        entity_token="entity-1",
        config=AgentConfig(str(old_source)),
    )
    receipt = HomeReceipt(
        actor="worker",
        entity_token="entity-1",
        resource_token="home-resource-1",
        path=str(home),
        owner_uid=os.getuid() if hasattr(os, "getuid") else 0,
    )
    return run_config_rebind(
        _DryRunOwner(agent, receipt),
        "worker",
        source=str(source),
        rollback_receipt_id=None,
        dry_run=True,
    )


def success_result(method: str) -> dict[str, Any]:
    if method == "agent.migrate.preflight":
        return preflight_result()
    if method in {"agent.migrate.execute", "agent.migrate.rollback"}:
        return migration_result()
    raise AssertionError(f"{method} needs its real dry-run producer result")


def reconstructed(error: BaseException) -> BaseException:
    return MigrationFailure.from_exception(error).to_exception()


def rebind_error(
    code: str, message: str = "legacy rebind refusal", data: dict[str, Any] | None = None
) -> BaseException:
    return reconstructed(ConfigRebindError(code, message, data=data))


def home_migration_error() -> BaseException:
    return reconstructed(
        AgentHomeMigrationError("unsafe-source", "preflight-source", actor="worker")
    )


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

    def agent_migration_request(self, method: str, params: dict[str, Any]) -> Any:
        self.calls.append((method, params))
        if self.error is not None:
            raise self.error
        if callable(self.result):
            return deepcopy(self.result(method, params))
        if self.result is not None:
            return deepcopy(self.result)
        return success_result(method)

    def agent_request(self, method: str, params: dict[str, Any]) -> Any:
        return self.agent_migration_request(method, params)


class UserAgentRegistry:
    def __init__(self) -> None:
        self.record = SimpleNamespace(
            actor=USER_AGENT_NAME,
            capabilities={"template": "user"},
        )

    def get(self, _target: object) -> Any:
        return self.record


__all__ = [
    "HOME_MIGRATION_METHODS",
    "LegacyApp",
    "MIGRATION_METHODS",
    "MIGRATION_PHASES",
    "UserAgentRegistry",
    "dry_run_rebind_result",
    "home_migration_error",
    "migration_record",
    "migration_result",
    "params_for",
    "preflight_result",
    "rebind_error",
    "reconstructed",
    "success_result",
]
