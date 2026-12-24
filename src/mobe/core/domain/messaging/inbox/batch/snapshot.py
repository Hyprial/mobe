"""Freeze one selection into an ordered, cursor-authenticated snapshot."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import replace

from mobe.core.domain.messaging.inbox.actor.errors import InboxAuthorityUnavailable
from mobe.core.runtime.ports import StorageError, published_message_origin
from mobe.core.domain.messaging.inbox.batch.contract import (
    SOURCE_INBOX,
    SOURCE_NOTICE,
    BatchCursor,
    BatchItem,
    BatchMember,
    BatchRow,
    BatchSelection,
    BatchSnapshot,
    class_rank,
)
from mobe.core.domain.messaging.inbox.batch.cursor import encode_cursor

__all__ = ["build_snapshot"]


def _decoded_payload(payload: bytes) -> object:
    try:
        return json.loads(payload)
    except (ValueError, RecursionError):
        return {}


def _prepare_item(
    row: BatchRow,
    origin_resolver: Callable[[object, str], dict[str, object]],
) -> BatchItem:
    item = None
    try:
        item = BatchItem.from_row(row)
        return item.with_origin(dict(origin_resolver(_decoded_payload(item.payload), item.sender)))
    except (sqlite3.Error, OSError, InboxAuthorityUnavailable, StorageError):
        raise
    except Exception as error:  # noqa: BLE001
        return replace(item or BatchItem.unclassified(row), display_error=type(error).__name__)


def build_snapshot(
    selection: BatchSelection,
    *,
    key: bytes,
    preserve_order: bool = False,
    _origin_resolver_for_test: Callable[
        [object, str], dict[str, object]
    ] | None = None,
) -> BatchSnapshot:
    """Classify, sort and authenticate one authority selection.

    Fresh selections use class and arrival order; cursor selections retain
    the captured member order. ``createdAtMs`` is displayed metadata only.
    """

    origin_resolver = _origin_resolver_for_test or published_message_origin
    prepared = [(row, _prepare_item(row, origin_resolver)) for row in selection.rows]
    if not preserve_order:
        prepared.sort(key=lambda pair: (class_rank(pair[1]), pair[0].ordinal))
    items = tuple(item for _, item in prepared)
    members = tuple(
        BatchMember(
            source=SOURCE_NOTICE if row.source == SOURCE_NOTICE else SOURCE_INBOX,
            message_id=row.message.message_id,
            ordinal=row.ordinal,
        )
        for row, _ in prepared
    )
    cursor = BatchCursor(
        actor=selection.actor,
        bounds=selection.bounds,
        members=members,
        deferred=selection.deferred,
        predecessor_digest=selection.predecessor_digest,
    )
    return BatchSnapshot(
        actor=selection.actor,
        cursor=encode_cursor(cursor, key),
        items=items,
        bounds=selection.bounds,
        total_body_bytes=sum(item.body_bytes for item in items),
    )
