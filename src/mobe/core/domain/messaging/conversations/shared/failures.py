"""The five ways a conversation call can fail."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import sqlite3

from mobe.core.domain.messaging.conversations.record.contracts import RecordUnavailable, unknown_commit_state
from mobe.core.runtime.ports import StorageError


class ConversationError(Exception):
    """Base of every failure of the conversation interface."""


class NotFound(ConversationError):
    """No such conversation or message; tell the user."""


class NotAllowed(ConversationError):
    """The caller may not do this; tell the user."""


class InvalidContent(ConversationError):
    """Empty, too long, or an operation ID already used for other content."""


class Unavailable(ConversationError):
    """Nothing was saved; try again with the same operation ID."""


class OutcomeUnknown(ConversationError):
    """It may be saved; repeating with the same operation ID never doubles it."""


@contextmanager
def storage_failures() -> Iterator[None]:
    """Turn a failure of the store or the local index into one of the five."""

    try:
        yield
    except StorageError as error:
        if unknown_commit_state(error) is not None:
            raise OutcomeUnknown(str(error)) from error
        if error.code == "too-large":
            raise InvalidContent(str(error)) from error
        if error.code in ("not-a-member", "not-owner", "protected-path"):
            raise NotAllowed(str(error)) from error
        raise Unavailable(str(error)) from error
    except (OSError, sqlite3.Error, RecordUnavailable) as error:
        raise Unavailable(str(error)) from error
