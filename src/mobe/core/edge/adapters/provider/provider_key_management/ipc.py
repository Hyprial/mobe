# Decision record (coordinator ruling 2026-12-10, Batch B inventory table 1):
# - agent.provider.allow, agent.provider.revoke and agent.provider.status were
#   retired with their CLI commands, so their declarations, examples and
#   handlers are gone. preauthorize stays: agent.model.*, user.provider.* and
#   agent.secret.provider-list still admit only a local operator through it.
# Decision (#1637, owner 2026-12-21, d-agent-acts-as-user): any caller on this
#   home's local IPC socket is the operator, Agent sessions included; every
#   other origin is refused with LOCAL_OPERATOR_REQUIRED.
"""Operator-only admission shared by the owner-scoped key and model methods."""
from __future__ import annotations

from typing import Any, Mapping

from mobe.kernel import ipc_errors

_REFUSED = "provider key methods accept only a local operator over ipc"


def preauthorize(method: str, app: Any, params: Mapping[str, Any], *,
                 trusted_message_origin: str | None = None) -> None:
    """Refuse every origin except this home's local IPC socket, before schema checks."""
    ipc_errors.require_local_operator(trusted_message_origin, _REFUSED)
