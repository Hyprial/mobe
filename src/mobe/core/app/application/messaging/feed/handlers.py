"""Compose feed requests with current conversation and owner-home storage."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.app.application.messaging.inbox_surface.history import conversation_authority
from mobe.core.runtime.ports import StorageError
from mobe.kernel import DaemonRequestError, ipc_errors

from .service import FeedService

JsonObject = dict[str, Any]


def _write_refused(error: Exception, unavailable: DaemonRequestError) -> DaemonRequestError:
    state = getattr(error, "commit_state", None)
    if state is None and isinstance(error, StorageError) and error.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN:
        state = error.details.get("commitState") or "unknown"
    if state is None:
        return unavailable
    return ipc_errors.SubmitOutcomeUnknownError(
        "the feed write may or may not be saved; read the block state before writing again",
        {"commitState": str(state)},
    )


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
_WRITE_METHODS = frozenset({"feed.blocks.like.set", "feed.blocks.save.set", "feed.blocks.read"})


def feed_service_for(app: Any) -> FeedService:
    from mobe.core.domain.messaging.interface import ConversationReactions, PersonalState

    existing = getattr(app, "_feed_service", None)
    if isinstance(existing, FeedService):
        return existing

    def resolve() -> tuple[Any, str]:
        placement = app._conversation_placement
        if placement is None or placement.closed:
            raise ipc_errors.DaemonUnavailableError("conversation storage is closed")
        authority = conversation_authority(app)
        space = placement.write_space(authority) if authority else None
        if not space:
            raise ipc_errors.DaemonUnavailableError("no conversation authority")
        return placement.fs(), space

    service = FeedService(
        app, blocks_port=ConversationReactions(resolve), personal_port=PersonalState(resolve),
    )
    app._feed_service = service
    return service


def feed_dispatch(
    method: str,
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> JsonObject:
    from mobe.core.domain.messaging.interface import RecordUnavailable

    try:
        if method == "feed.blocks.recover":
            from .recovery import recover

            return recover(app, dict(params), trusted_message_origin)
        attr = _METHOD_MAP[method]
        return getattr(feed_service_for(app), attr)(
            dict(params), trusted_origin=trusted_message_origin, method=method,
        )
    except (StorageError, RecordUnavailable, OSError) as error:
        unavailable = ipc_errors.DaemonUnavailableError("conversation state cannot be accessed")
        if method in _WRITE_METHODS:
            raise _write_refused(error, unavailable) from None
        raise unavailable from error


class _FeedMixin:
    """Application cluster mixin exposing ``dispatch_feed_request`` on DaemonApplication."""

    def dispatch_feed_request(
        self,
        method: str,
        params: Mapping[str, Any],
        _trusted_message_origin: str | None = None,
    ) -> JsonObject:
        return feed_dispatch(method, self, params, trusted_message_origin=_trusted_message_origin)


__all__ = ["_FeedMixin", "feed_dispatch", "feed_service_for"]
