"""Daemon request catalog dispatch for the 9 conversation-backed ``feed.blocks.*`` operations.

Decision notes (feed/recap slice 4c, 2026-12-13):

- Resolves the per-application ``FeedService`` (preferring an injected
  ``app._feed_service`` in tests, otherwise wiring OrgFS block-map and
  personal-state ports over ``app._conversation_placement``).
- ``feed_dispatch`` accepts ONLY ``feed.blocks.*`` method names (no legacy
  ``feed.*`` alias).
- Default ports resolve ``placement.fs()`` and ``placement.write_space(authority)``
  fresh on every call and refuse when placement is closed or authority is
  missing so closed/rebound homes never issue stale or lost-authority writes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.app.application.messaging.inbox_surface.history import _conversation_authority

from .service import FeedService
from .storage import OrgFsBlockMapPort, OrgFsPersonalStatePort

JsonObject = dict[str, Any]

_METHOD_MAP = {
    "feed.blocks.list": "list_feed",
    "feed.blocks.get": "get_item",
    "feed.blocks.like.set": "set_like",
    "feed.blocks.save.set": "set_save",
    "feed.blocks.read": "mark_read",
    "feed.blocks.related.list": "list_related",
    "feed.blocks.status": "status",
    "feed.blocks.replies.list": "list_replies",
    "feed.blocks.ref.resolve": "resolve_ref",
}


def _default_ports(app: Any) -> tuple[OrgFsBlockMapPort, OrgFsPersonalStatePort]:
    def fs_fn() -> Any:
        placement = getattr(app, "_conversation_placement", None)
        if placement is None or getattr(placement, "closed", False):
            return None
        return placement.fs()

    def space_fn(_key: str) -> str | None:
        placement = getattr(app, "_conversation_placement", None)
        if placement is None or getattr(placement, "closed", False):
            return None
        authority = _conversation_authority(app)
        return None if not authority else placement.write_space(authority)

    return (
        OrgFsBlockMapPort(fs_fn=fs_fn, space_fn=space_fn),
        OrgFsPersonalStatePort(fs_fn=fs_fn, space_fn=space_fn),
    )


def feed_service_for(app: Any) -> FeedService:
    existing = getattr(app, "_feed_service", None)
    if isinstance(existing, FeedService):
        return existing
    default_blocks, default_personal = _default_ports(app)
    blocks_port = getattr(app, "_conversation_blocks_port", None) or default_blocks
    personal_port = getattr(app, "_personal_state_port", None) or default_personal
    service = FeedService(app, blocks_port=blocks_port, personal_port=personal_port)
    try:
        app._feed_service = service
    except (AttributeError, TypeError):
        pass
    return service


def feed_dispatch(
    method: str,
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> JsonObject:
    attr = _METHOD_MAP[method]
    return getattr(feed_service_for(app), attr)(
        dict(params), trusted_origin=trusted_message_origin, method=method,
    )


class _FeedMixin:
    """Application cluster mixin exposing ``_ipc_feed_request`` on DaemonApplication."""

    def _ipc_feed_request(
        self,
        method: str,
        params: Mapping[str, Any],
        _trusted_message_origin: str | None = None,
    ) -> JsonObject:
        return feed_dispatch(method, self, params, trusted_message_origin=_trusted_message_origin)


__all__ = ["_FeedMixin", "feed_dispatch", "feed_service_for"]
