"""Representation checks for caller-owned inbox command content."""

import json
from collections.abc import Callable
from dataclasses import is_dataclass
from enum import Enum
from functools import cache
from threading import Lock
from types import UnionType
from typing import Any, Literal, get_args, get_origin, get_type_hints

from mobe.error.codes import INBOX_CONTENT_INVALID
from mobe.core.runtime.ports.interface import harness_failure_code_error
from mobe.kernel import RequestPortError

from mobe.core.domain.messaging.inbox.batch.contract import BatchCursor
from mobe.core.domain.messaging.inbox.contracts import ports
from mobe.core.domain.messaging.inbox.contracts.api import InboxMessage
from mobe.core.domain.messaging.inbox.tracking.progress import (
    PROGRESS_INTENT,
    ProgressEvent,
    decode_progress_event,
    encode_progress_event,
)


class InboxContentInvalid(RequestPortError):
    def __init__(self, detail: str, *, field: str | None = None) -> None:
        super().__init__(INBOX_CONTENT_INVALID, detail)
        self.field = field


class ContentRefusalWarnings:
    """Warn once per input kind, code and schema field for this owner."""

    def __init__(self, log: Callable[..., None]) -> None:
        self._log = log
        self._seen: set[tuple[str, str, str]] = set()
        self._lock = Lock()

    def warn(self, kind: str, code: str, field: str) -> None:
        key = (kind, code, field)
        with self._lock:
            if key in self._seen:
                return
            self._seen.add(key)
        self._log("warn", "inbox.content_refused", code=code, field=field)


_COMMAND_TYPES = frozenset(get_args(ports.InboxCommand))
_NONE = type(None)
_PARSE_FROM_CONTAINERS = 256


@cache
def _fields(model: type) -> tuple[tuple[str, object], ...]:
    hints = get_type_hints(model)
    if model is ports.BatchSnapshotCommand:
        hints.update(cursor=BatchCursor | None, after=BatchCursor | None)
    return tuple(hints.items())


def require_sqlite_integer(value: int, field: str) -> None:
    if not -(1 << 63) <= value < (1 << 63):
        raise InboxContentInvalid(f"{field} is outside the supported integer range", field=field)


def _record(value: object, model: type, path: str = "") -> None:
    for field, field_type in _fields(model):
        if path or field != "correlation_id":
            _check(getattr(value, field), field_type, f"{path}.{field}" if path else field)


def _check_payload(payload: bytes, field: str) -> None:
    """Check that a JSON payload can be parsed.

    Payloads that are not JSON stay valid opaque bytes. The parser decides;
    ``_PARSE_FROM_CONTAINERS`` is not a content limit. It only selects the
    payloads for which the parse is needed.
    """

    if payload.count(b"{") + payload.count(b"[") < _PARSE_FROM_CONTAINERS:
        return
    try:
        json.loads(payload)
    except ValueError:
        return
    except RecursionError:
        raise InboxContentInvalid(f"{field} cannot be parsed", field=field) from None


def _check(value: object, expected: object, field: str) -> None:
    origin = get_origin(expected)
    if origin is UnionType:
        required, optional = get_args(expected)
        assert optional is _NONE
        if value is not None:
            _check(value, required, field)
        return
    if origin is Literal:
        if not isinstance(value, str) or value not in get_args(expected):
            raise InboxContentInvalid(f"{field} has an unsupported value", field=field)
        return
    if origin is tuple:
        _check_tuple(value, get_args(expected), field)
        return
    if expected == dict[str, Any]:
        if not isinstance(value, dict):
            raise InboxContentInvalid(f"{field} must be an object", field=field)
        return
    if not isinstance(expected, type):
        raise TypeError(f"unsupported inbox contract type: {expected!r}")
    if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
        raise InboxContentInvalid(f"{field} must be {expected.__name__}", field=field)
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise InboxContentInvalid(f"{field} must be valid UTF-8", field=field) from None
    elif expected is int:
        require_sqlite_integer(value, field)
    elif is_dataclass(expected):
        _record(value, expected, field)
        if isinstance(value, InboxMessage):
            _check_payload(value.payload, f"{field}.payload")
    elif expected not in (bool, bytes) and not issubclass(expected, Enum):
        raise TypeError(f"unsupported inbox contract type: {expected!r}")


def _check_tuple(value: object, types: tuple[object, ...], field: str) -> None:
    if not isinstance(value, tuple):
        raise InboxContentInvalid(f"{field} must be a tuple", field=field)
    if len(types) == 2 and types[1] is Ellipsis:
        for item in value:
            _check(item, types[0], field)
    elif len(value) == len(types):
        for item, expected in zip(value, types, strict=True):
            _check(item, expected, field)
    else:
        raise InboxContentInvalid(f"{field} must contain {len(types)} values", field=field)


def validate_message_content(message: InboxMessage) -> None:
    _check(message, InboxMessage, "message")


def _encode_progress_content(event: ProgressEvent) -> bytes:
    try:
        return encode_progress_event(event)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise InboxContentInvalid("event cannot be encoded") from None


def _validate_received_progress(message: InboxMessage) -> None:
    try:
        event = decode_progress_event(message.payload)
    except (ValueError, RecursionError):
        raise InboxContentInvalid("progress payload cannot be decoded", field="message.payload") from None
    if event is None:
        raise InboxContentInvalid("progress payload does not match the contract", field="message.payload")
    _check(event.delivery_id, str, "event.delivery_id")


def harness_failure_input_error(
    failure_code: str, max_attempts: int, backoff_ms: tuple[int, ...],
) -> str | None:
    code_error = harness_failure_code_error(failure_code)
    if code_error is not None:
        return code_error
    if max_attempts < 1:
        return "max_attempts must be positive"
    if not backoff_ms or any(delay < 1 for delay in backoff_ms):
        return "backoff_ms must contain positive delays"
    return None


def validate_command_content(command: object) -> bytes | None:
    """Validate caller inputs before writes and return an encoded progress payload if needed."""
    model = type(command)
    if model not in _COMMAND_TYPES:
        return None
    _record(command, model)
    if isinstance(command, ports.SubmitProgressCommand):
        return _encode_progress_content(command.event)
    if isinstance(command, (ports.ReceiveMessageCommand, ports.ReceiveProgressCommand)):
        if command.message.intent == PROGRESS_INTENT:
            _validate_received_progress(command.message)
    if isinstance(command, ports.SettleHarnessFailureCommand):
        detail = harness_failure_input_error(command.failure_code, command.max_attempts, command.backoff_ms)
        if detail is not None:
            raise InboxContentInvalid(detail)
    if isinstance(command, ports.CompleteMemberTurnsCommand) and not command.reports:
        raise InboxContentInvalid("reports must contain at least one turn")
    if isinstance(command, ports.BatchSnapshotCommand) and command.cursor is not None and command.after is not None:
        raise InboxContentInvalid("cursor and afterCursor are mutually exclusive")
    if isinstance(command, ports.FetchPendingCommand) and command.completed_turn and command.only is None:
        raise InboxContentInvalid("completed_turn requires an explicit candidate id")
    if (
        isinstance(command, ports.CompleteReplyReminderCommand)
        and command.notice is not None
        and command.notice.intent != "system"
    ):
        raise InboxContentInvalid("system notice intent must be 'system'")
    return None
