"""What the daemon tells OrgFS before it binds its spaces (#1808, O1)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mobe.core.app.composition.cells import CellSpaces
from mobe.core.domain.cells.kinds.org.org_directory import is_org_acl_space, is_org_directory_space
from mobe.core.edge.adapters.transport.transport.session_actor import (
    DEFAULT_CALLBACK_REGISTRATION_CAPACITY,
    DEFAULT_DECLARATION_CAPACITY,
)


def registration_room(
    transport: Any, *, declarations: int = DEFAULT_DECLARATION_CAPACITY,
) -> Callable[[], tuple[int, int]] | None:
    """Free declarations and callback registrations; None for a transport without limits.

    The projection does not count rebuild hooks, declarations in progress or
    hooks of other owners.  OrgFS adds its own hooks and keeps a reserve.
    """

    projection = getattr(transport, "projection", None)
    callbacks = getattr(transport, "callback_pool_snapshot", None)
    if projection is None or callbacks is None:
        return None

    def room() -> tuple[int, int]:
        pool = callbacks()
        return (
            declarations - projection().registrations - pool.retired,
            DEFAULT_CALLBACK_REGISTRATION_CAPACITY - pool.registrations,
        )

    return room


def spaces_bound_first(fs: Any) -> tuple[str, ...]:
    """Personal spaces, then org directories and their ACL spaces.

    Conversations live in these two kinds of space, so they come before the
    others when the transport cannot hold every space.
    """

    homes = tuple(ref.space_id for ref in CellSpaces(fs).home_spaces())
    orgs = tuple(
        info.space_id for info in fs.spaces()
        if is_org_directory_space(info.name) or is_org_acl_space(info.name)
    )
    return homes + orgs


__all__ = ["registration_room", "spaces_bound_first"]
