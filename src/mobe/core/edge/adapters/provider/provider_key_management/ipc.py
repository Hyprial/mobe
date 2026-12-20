# Decision record (coordinator ruling 2026-12-10, Batch B inventory table 1):
# - agent.provider.allow, agent.provider.revoke and agent.provider.status were
#   retired with their CLI commands, so their declarations, examples and
#   handlers are gone. preauthorize stays: agent.model.*, user.provider.* and
#   agent.secret.provider-list still admit only a local operator through it.
# Decision (#1582, t1rd 2026-12-21): admission also runs the application's
#   process-topology check (``_is_local_operator``, the one owner device
#   approval uses).  A peer outside the local operator topology is refused
#   with LOCAL_OPERATOR_REQUIRED; worker origin and identity params keep
#   CALLER_NOT_AUTHORIZED (KP-308).  ``local_operator_peer`` is the one
#   fail-closed wrapper; userKey and the preview confirmation protocol use it
#   through this adapter's interface.
"""Operator-only admission shared by the owner-scoped key and model methods."""
from __future__ import annotations

from typing import Any, Mapping

from mobe.kernel import DaemonRequestError, ipc_errors

_IDENTITY_PARAMS = ("actor", "sessionRef")
_REFUSED = "provider key methods accept only a local operator over ipc"
_TOPOLOGY = "provider key methods require the local operator process, not a managed one"


def local_operator_peer(app: Any, params: Mapping[str, Any], origin: str | None) -> bool:
    """Run the application's process-topology check for the current peer; a missing or failing check refuses."""
    check = getattr(app, "_is_local_operator", None)
    if not callable(check):
        return False
    try:
        return bool(check(params, origin))
    except Exception:
        return False


def preauthorize(method: str, app: Any, params: Mapping[str, Any], *,
                 trusted_message_origin: str | None = None) -> None:
    """Refuse every caller except the local operator topology over ipc, before schema checks."""
    if trusted_message_origin != "ipc" or any(key in params for key in _IDENTITY_PARAMS):
        raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, _REFUSED)
    if not local_operator_peer(app, params, trusted_message_origin):
        raise DaemonRequestError(ipc_errors.LOCAL_OPERATOR_REQUIRED, _TOPOLOGY)
