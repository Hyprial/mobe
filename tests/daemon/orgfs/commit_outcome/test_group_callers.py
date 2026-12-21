# Decisions (slice #1550, lead ruling 2026-12-21 on the third commit outcome):
# - OrgFS answers ``SUBMIT_OUTCOME_UNKNOWN`` when a commit can be proved neither
#   saved nor absent.  Every group-message method must hand that code to its
#   caller: not DAEMON_ERROR (undeclared code), not INVALID_ARGUMENT, and not
#   DAEMON_UNAVAILABLE, which invites the same call again as if nothing happened.
# - The fault is the real one: the write commits, then the store breaks and
#   cannot be opened again, so OrgFS itself decides that the state is unknown.
#   The memory store injects it; ``test_fault_sweep`` covers the file store.
# - Calls enter through ``app.handle`` (production registry), which is where an
#   undeclared code would be folded.
# - ``conversations.title.set`` is declared only (no handler yet) and
#   ``conversations.admission`` writes no document, so neither is in ``CALLS``.
"""An undecidable commit reaches the caller of every group-message method."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER,
    deliver_row,
    group_daemon,
    handle,
    make_group,
    reply,
    send,
)
from tests.support.golden.app import golden_daemon as golden_daemon

UNKNOWN = ipc_errors.SUBMIT_OUTCOME_UNKNOWN


def _seed(booted: Any) -> dict[str, str]:
    group = make_group(booted)
    booted.advance()
    message = send(booted, group, "first", key="seed-message", kind="recap")["messageId"]
    deliver_row(booted, group, message, "alpha", row_id="row-1")
    booted.advance()
    return {"group": group, "message": message}


CALLS: dict[str, Callable[[Any, dict[str, str]], Any]] = {
    "message.send": lambda b, s: send(b, s["group"], "second", key="unknown-send"),
    "message.reply": lambda b, _s: reply(b, "alpha", "row-1", "on it"),
    "conversations.post": lambda b, s: handle(
        b, "conversations.post", conversationId=s["group"], message="posted", summary="posted",
        idempotencyKey="unknown-post-0123456789"),
    "conversations.create": lambda b, _s: handle(
        b, "conversations.create", title="another", members=["alpha"], idempotencyKey="unknown-create"),
    "conversations.group.create": lambda b, s: handle(
        b, "conversations.group.create", groupId=s["group"], title="child",
        idempotencyKey="unknown-child-0123456789"),
    "conversations.members.add": lambda b, s: handle(
        b, "conversations.members.add", conversationId=s["group"], member="gamma",
        idempotencyKey="unknown-add"),
    "conversations.members.remove": lambda b, s: handle(
        b, "conversations.members.remove", conversationId=s["group"], memberId=b.agent_id("beta"),
        idempotencyKey="unknown-remove"),
    "conversations.members.publish.set": lambda b, s: handle(
        b, "conversations.members.publish.set", conversationId=s["group"], memberId=b.agent_id("alpha"),
        canPublish=True),
    "conversations.block.edit": lambda b, s: handle(
        b, "conversations.block.edit", conversationId=s["group"], blockId=s["message"], message="edited"),
    "conversations.read.mark": lambda b, s: handle(
        b, "conversations.read.mark", conversationId=s["group"], throughMessageId=s["message"]),
}


def _break_the_store(booted: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The next commit is durable, then its store cannot be opened again."""

    fs = booted.fs.inner
    fired: list[str] = []

    def refuse(space_id: str, _create: bool) -> Any:
        fired.append(space_id)
        raise OSError("disk gone")

    spaces = {row.space_id for row in fs.spaces()}
    monkeypatch.setattr(fs, "_store_factory", refuse)
    for space in spaces:
        fs._registry(space).store.fail_next("commit.after")
    return fired


@pytest.mark.parametrize("method", sorted(CALLS))
def test_an_undecidable_commit_is_unknown_to_the_caller(golden_daemon, monkeypatch, method) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    seeded = _seed(booted)
    fired = _break_the_store(booted, monkeypatch)

    with pytest.raises(DaemonRequestError) as raised:
        CALLS[method](booted, seeded)

    assert fired, "the fault was never reached"
    assert (raised.value.code, raised.value.data) == (UNKNOWN, {"commitState": "unknown"})
    assert not isinstance(raised.value, ipc_errors.TransientDaemonError)


@pytest.mark.parametrize("method", sorted({*CALLS, "conversations.title.set"}))
def test_the_unknown_outcome_is_declared_and_never_retried(method) -> None:
    spec = next(item for item in METHOD_REGISTRY.specs if item.name == method)
    declared = {error.code: error for error in spec.errors}
    assert "commitState" in declared[UNKNOWN].data_schema["properties"]
    assert spec.retry == "never"


def test_a_definite_failure_stays_unavailable(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = _seed(booted)["group"]
    booted.fs.down = True
    with pytest.raises(DaemonRequestError) as raised:
        send(booted, group, "refused", OWNER, key="definite")
    assert raised.value.code == ipc_errors.DAEMON_UNAVAILABLE
