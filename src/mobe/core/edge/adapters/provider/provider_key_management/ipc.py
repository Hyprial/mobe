# Decision record (coordinator ruling 2026-12-10, Batch B inventory table 1):
# - agent.provider.allow, agent.provider.revoke and agent.provider.status were
#   retired with their CLI commands, so their declarations, examples and
#   handlers are gone. preauthorize stays: agent.model.*, user.provider.* and
#   agent.secret.provider-list still admit only a local operator through it.
"""Operator-only admission shared by the owner-scoped key and model methods."""
from __future__ import annotations

from typing import Any, Mapping

from mobe.kernel import DaemonRequestError, ipc_errors

_IDENTITY_PARAMS = ("actor", "sessionRef")
_REFUSED = "provider key methods accept only a local operator over ipc"


def preauthorize(method: str, app: Any, params: Mapping[str, Any], *,
                 trusted_message_origin: str | None = None) -> None:
    """Refuse every caller except a non-interactive local operator over ipc, before schema checks."""
    refused = trusted_message_origin != "ipc" or any(key in params for key in _IDENTITY_PARAMS)
    if not refused:
        peer_pid = getattr(getattr(app, "_ipc_peer", None), "pid", None)
        if peer_pid is not None:
            interactive = getattr(app, "_interactive_identity_binding_peer", None)
            refused = interactive is None or bool(interactive(peer_pid))
    if refused:
        raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, _REFUSED)
