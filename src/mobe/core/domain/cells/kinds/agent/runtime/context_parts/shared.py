"""Shared native credential checks, without owning credentials or launch state.

Stateless shared-credential validation moved to
mobe.core.runtime.ports.agent_runtime; this module re-exports those validators
and retains registry-backed status projection.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mobe.core.runtime.ports.interface import (
    validate_shared_credential_binding,
    validate_shared_credential_environment,
)

__all__ = [
    "shared_credential_status",
    "validate_shared_credential_binding",
    "validate_shared_credential_environment",
]


def shared_credential_status(*, registry: Any, agent: Any) -> list[dict[str, object]]:
    """Project configured link health for ``agent list`` without reading values."""
    from ..context import (
        AgentRuntimeError,
        SharedCredentialBinding,
        SHARED_CREDENTIAL_INVALID,
        _NATIVE_CREDENTIAL_NAME,
        validate_shared_credential_binding,
    )

    config = agent.config
    if config is None or not config.shared_credentials:
        return []
    try:
        agent_home = Path(registry.home_receipt(agent.actor).path)
    except (OSError, RuntimeError, ValueError) as error:
        return [
            {
                "harness": harness,
                "authMode": "native-shared-link",
                "status": "error",
                "code": SHARED_CREDENTIAL_INVALID,
                "error": f"agent {agent.actor} shared credential home is unavailable: {error}",
            }
            for harness, _target in config.shared_credentials
        ]
    rows: list[dict[str, object]] = []
    for harness, target in config.shared_credentials:
        native = (
            agent_home
            / "secrets"
            / "native"
            / harness
            / _NATIVE_CREDENTIAL_NAME[harness]
        )
        binding = SharedCredentialBinding(
            actor=agent.actor,
            harness=harness,
            native_path=native,
            target_path=Path(target),
            agent_cwd=None if agent.cwd is None else Path(agent.cwd),
        )
        row: dict[str, object] = {
            "harness": harness,
            "authMode": "native-shared-link",
        }
        try:
            validate_shared_credential_binding(binding)
        except AgentRuntimeError as error:
            row.update(
                status="error",
                code=error.code or SHARED_CREDENTIAL_INVALID,
                error=str(error),
            )
        else:
            row["status"] = "warning" if harness == "pi" else "ready"
            if harness == "pi":
                row["warning"] = (
                    "Pi 0.85.1 locks the per-agent link path, so concurrent "
                    "refreshes are not mutually excluded"
                )
        rows.append(row)
    return rows
