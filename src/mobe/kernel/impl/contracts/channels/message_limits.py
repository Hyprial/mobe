"""The shared length limit for identifiers and names that cross devices.

Sizes are UTF-8 bytes, ``mentions`` is an item count.  The check runs at live
entry points only; readers of stored data do not use it.
"""

from __future__ import annotations

import hashlib
from typing import Mapping, NamedTuple

from mobe.kernel.impl.contracts.daemon import ipc_errors

ID_MAX_BYTES = 1024
MESSAGE_ID_MAX_BYTES = ID_MAX_BYTES - 64
NAME_MAX_BYTES = 2048
MENTIONS_MAX = 256
REFUSAL_PROPERTIES = {
    "field": {"type": "string"},
    "maxBytes": {"type": "integer"},
    "maxItems": {"type": "integer"},
}


class Overlong(NamedTuple):
    """The first field over its limit: its name, its size and that limit."""

    field: str
    size: int
    limit: int


def overlong_field(
    *,
    ids: Mapping[str, object] | None = None,
    names: Mapping[str, object] | None = None,
    mentions: object = None,
    message_ids: Mapping[str, object] | None = None,
) -> Overlong | None:
    """The first field that is too long, or ``None``.

    A list or tuple is checked item by item under its field name.  A value
    that is not text is left to the type checks of its owner.
    """

    if isinstance(mentions, (list, tuple)) and len(mentions) > MENTIONS_MAX:
        return Overlong("mentions", len(mentions), MENTIONS_MAX)
    groups = (
        (message_ids or {}, MESSAGE_ID_MAX_BYTES),
        (ids or {}, ID_MAX_BYTES),
        ({"mentions": mentions}, ID_MAX_BYTES),
        (names or {}, NAME_MAX_BYTES),
    )
    for fields, limit in groups:
        for field, value in fields.items():
            for item in value if isinstance(value, (list, tuple)) else (value,):
                if not isinstance(item, str):
                    continue
                size = len(item.encode("utf-8", "surrogatepass"))
                if size > limit:
                    return Overlong(field, size, limit)
    return None


def check_derived_id(field: str, value: object, *, added: str) -> None:
    """Check an identifier that crosses only after the daemon has added *added* to it.

    The limit answered is the one that applies to the caller's own value.
    """

    if not isinstance(value, str):
        return
    limit = ID_MAX_BYTES - len(added.encode("utf-8", "surrogatepass"))
    if len(value.encode("utf-8", "surrogatepass")) > limit:
        raise _bytes_or_items(field, "maxBytes", limit)


def bounded_key(head: str, tail: str) -> str:
    """``head:tail``, with *tail* replaced by its digest when the key would not fit.

    A key that fits is unchanged, so rows stored under it still match.
    """

    key = f"{head}:{tail}"
    if len(key.encode("utf-8", "surrogatepass")) <= ID_MAX_BYTES:
        return key
    return f"{head}:{hashlib.sha256(tail.encode('utf-8', 'surrogatepass')).hexdigest()[:32]}"


def user_delivery_overflow(request: object) -> Overlong | None:
    """The first field of one user delivery over its limit, for sender and receiver."""

    return overlong_field(
        message_ids={"message_id": getattr(request, "message_id")},
        ids={
            name: getattr(request, name)
            for name in ("idempotency_key", "owner", "sender", "conversation_id", "attempt_id")
        },
    )


def refusal(found: Overlong) -> ipc_errors.DaemonRequestError:
    """The answer to a caller whose request holds *found*."""

    return _bytes_or_items(found.field, "maxItems" if found.limit == MENTIONS_MAX else "maxBytes", found.limit)


def _bytes_or_items(field: str, unit: str, limit: int) -> ipc_errors.DaemonRequestError:
    return ipc_errors.DaemonRequestError(
        ipc_errors.INVALID_ARGUMENT,
        f"{field} is over the shared length limit of {limit} "
        f"{'items' if unit == 'maxItems' else 'bytes'}",
        {"field": field, unit: limit},
    )


def check_lengths(
    *,
    ids: Mapping[str, object] | None = None,
    names: Mapping[str, object] | None = None,
    mentions: object = None,
    message_ids: Mapping[str, object] | None = None,
) -> None:
    """Refuse a request whose identifier or name is over the shared length limit."""

    found = overlong_field(ids=ids, names=names, mentions=mentions, message_ids=message_ids)
    if found is not None:
        raise refusal(found)
