"""Resolve User Cell recipients and scope local inbox registration to one submission."""

from contextlib import AbstractContextManager, closing, nullcontext
from typing import Any

from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors


def bound_inbox_target(app: Any, users: tuple[str, ...]) -> str | None:
    if not users:
        return None
    uid = app._bound_inbox_uid()
    if uid is None:
        raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "no trusted user binding")
    local = canonical_user_uri(uid)
    if local in users and app._local_delivery is None:
        raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "local user inbox is unavailable")
    return local


def inbox_route(app: Any, target: str, *, bound_target: str | None) -> AbstractContextManager:
    if target != bound_target:
        return nullcontext()
    if bound_inbox_target(app, (target,)) != target:
        raise DaemonRequestError(ipc_errors.TARGET_UNRESOLVED, "local user binding changed")
    return closing(app._local_delivery.register_actor(target))
