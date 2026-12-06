"""Resolve User Cell recipients and scope local inbox registration to one submission."""

from collections.abc import Iterable
from contextlib import AbstractContextManager, closing, nullcontext
from typing import Any

from mobe.core.runtime.ports.interface import is_user_target
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, is_user_id_segment, parse_user_uri


def uid_recipients(targets: Iterable[str]) -> tuple[str, ...]:
    users = tuple(target for target in targets if is_user_target(target))
    for target in users:
        if not is_user_id_segment(parse_user_uri(target) or ""):
            raise DaemonRequestError(
                ipc_errors.TARGET_UNRESOLVED, "a user recipient requires a stable uid", {"target": target},
            )
    return users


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
