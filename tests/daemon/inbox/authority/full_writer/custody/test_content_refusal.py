"""Content validation answers with a typed refusal and stores nothing."""

from contextlib import closing
from dataclasses import fields, replace
import json
import sqlite3
from typing import get_args

import pytest

from mobe.core.domain.messaging.alarm import Alarm
from mobe.core.domain.messaging.delivery.ports import BodyGrant
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    InboxAuthorityUnavailable,
    MemoryDeliveryTransport,
)
from mobe.core.domain.messaging.inbox.actor.events import ReconcileIoHandoffs
from mobe.core.domain.messaging.inbox.batch.contract import BatchBounds, BatchCursor, BatchMember
from mobe.core.domain.messaging.inbox.contracts import ports as p
from mobe.core.domain.messaging.inbox.contracts.content import (
    InboxContentInvalid,
    validate_command_content,
    validate_message_content,
)
from mobe.core.domain.messaging.inbox.contracts.origin import OriginClaimant
from mobe.core.domain.messaging.inbox.tracking.progress import ProgressEvent
from mobe.core.engine import ActorState
from mobe.kernel import PortCommandRejected, RequestPortError
from tests.daemon.inbox.authority.full_writer.support import (
    PARSED_PAYLOAD,
    _actor_host,
    _Events,
    _message,
    _wait_until,
    authority as authority,
    stop_parsing,
)
from unittest.mock import Mock


_MESSAGE = _message("sample")
_WRONG_TYPE = object()
_BIG = 1 << 70
_EVENT = ProgressEvent("d", "c", "a", "h", "thinking", 1, 1, "ok")
_GRANT = BodyGrant("inbox", 1, "a" * 64, "ref")
_CONSUMER = OriginClaimant.headless(_MESSAGE.recipient)
_CODE = "INBOX_CONTENT_INVALID"


def _cases():
    c = "case"
    m = _MESSAGE
    r = m.recipient
    return [
        (p.SubmitMessageCommand(c, replace(m, payload=_WRONG_TYPE)), p.SubmissionCompleted),
        (p.ReceiveMessageCommand(c, replace(m, created_at_ms=_BIG)), p.ReceiveCompleted),
        (p.AcknowledgeMessageCommand(c, r, _WRONG_TYPE), p.AcknowledgeCompleted),
        (p.HandOnMessageCommand(c, m, replace(m, payload=_WRONG_TYPE)), p.ReceiveCompleted),
        (p.RetryDueCommand(c, 1, 0, _WRONG_TYPE), p.RetryIoCompleted),
        (p.WakeOutboxRecipientCommand(c, r, _BIG), p.BoolMutationCompleted),
        (p.PruneInboxCommand(c, 1, 0, _BIG), p.InboxPruneCompleted),
        (p.GrantBodyReleaseCommand(c, replace(_GRANT, position=_BIG), 1), p.BoolMutationCompleted),
        (p.RefreshHoldCommand(c, m.message_id, _WRONG_TYPE), p.BoolMutationCompleted),
        (p.FailMessageCommand(c, r, m.message_id, _WRONG_TYPE), p.FailureMutationCompleted),
        (p.SettleHarnessFailureCommand(c, r, m.message_id, "failed", False, 1, (0,)), p.HarnessFailureSettled),
        (p.AcceptCustodyCommand(c, replace(m, payload=_WRONG_TYPE), "mailbox"), p.AcknowledgeCompleted),
        (p.RetryCustodyCommand(c, 1, 0, _BIG), p.RetryIoCompleted),
        (p.RetireOutboxReceiptCommand(c, m.sender, m.message_id, _BIG), p.BoolMutationCompleted),
        (p.ReceiveSystemNoticeCommand(c, replace(m, summary=5)), p.BoolMutationCompleted),
        (p.DrainSystemNoticesCommand(c, _WRONG_TYPE), p.MessagesMutationCompleted),
        (p.DismissSystemNoticeCommand(c, m.message_id, _WRONG_TYPE), p.BoolMutationCompleted),
        (p.BatchSnapshotCommand(c, r, (r,), cursor=_WRONG_TYPE), p.BatchSnapshotCompleted),
        (p.SubmitProgressCommand(c, replace(_EVENT, detail={"invalid": _WRONG_TYPE}), r), p.BoolMutationCompleted),
        (p.ReceiveProgressCommand(c, replace(m, payload=_WRONG_TYPE)), p.BoolMutationCompleted),
        (p.FetchPendingCommand(c, r, only=(_WRONG_TYPE,)), p.MessagesMutationCompleted),
        (p.AdmittedPendingCommand(c, r, exclude=(_WRONG_TYPE,)), p.MessagesMutationCompleted),
        (p.AdmittedDispatchableCommand(c, r, origin_claim=_WRONG_TYPE), p.MessagesMutationCompleted),
        (p.ClaimOriginCommand(c, r, (m.message_id,), replace(_CONSUMER, owner_id=_WRONG_TYPE)), p.OriginClaimCompleted),
        (p.ReleaseOriginClaimsCommand(c, (m.message_id,), r, _BIG), p.BoolMutationCompleted),
        (p.PruneOutboxCommand(c, 1, 0, (_WRONG_TYPE,)), p.OutboxPruneCompleted),
        (p.EmitAlarmCommand(c, Alarm("a", "m", "c", m.sender, r, _WRONG_TYPE, "agent")), p.AlarmCompleted),
        (p.ReserveMemberDelivery(c, r, "m", "l", "d", (m.message_id,), (r,), None, _BIG), p.MemberDeliveryResult),
        (p.RetryMemberDelivery(c, r, "m", "d", _BIG), p.MemberDeliveryResult),
        (p.ConfirmMemberDelivery(c, r, "m", "l", "d", _BIG, "t"), p.BoolMutationCompleted),
        (p.CompleteMemberTurnsCommand(c, r, "m", "l", (("r", _BIG),), "completed", 15, "d"), p.MemberTurnsCompleted),
        (p.AckMemberTurnCommand(c, _WRONG_TYPE), p.BoolMutationCompleted),
        (p.CompleteReplyReminderCommand(c, "e", replace(m, summary=5)), p.BoolMutationCompleted),
        (p.DiscardRetriesCommand(c, "owner", "machine", "name", _WRONG_TYPE, "id"), p.BoolMutationCompleted),
    ]


def test_matrix_covers_all_caller_commands_with_content():
    assert {type(command) for command, _ in _cases()} == set(get_args(p.InboxCommand)) - {p.CloseInboxCommand}


_CURSOR = BatchCursor(_MESSAGE.recipient, BatchBounds(0, 0, 0), (), ())
_VALUE_CASES = [
    pytest.param(p.ReceiveMessageCommand("boolean", replace(_MESSAGE, created_at_ms=True)),
                 p.ReceiveCompleted, id="boolean-is-not-an-integer"),
    pytest.param(p.BatchSnapshotCommand(
        "literal", _MESSAGE.recipient, (_MESSAGE.recipient,),
        cursor=replace(_CURSOR, members=(BatchMember("unsupported", _MESSAGE.message_id, 1),)),
    ), p.BatchSnapshotCompleted, id="unsupported-batch-source-literal"),
    pytest.param(p.CompleteMemberTurnsCommand("reports", _MESSAGE.recipient, "m", "l", (), "completed", 15, "d"),
                 p.MemberTurnsCompleted, id="empty-member-turn-reports"),
    pytest.param(p.BatchSnapshotCommand("cursor", _MESSAGE.recipient, (_MESSAGE.recipient,),
                                       cursor=_CURSOR, after=_CURSOR),
                 p.BatchSnapshotCompleted, id="mutually-exclusive-batch-cursors"),
    pytest.param(p.CompleteReplyReminderCommand("reminder", "e", _MESSAGE),
                 p.BoolMutationCompleted, id="reply-reminder-requires-system-intent"),
    pytest.param(p.ReceiveMessageCommand("deadline", _MESSAGE, (1 << 63) - 1), p.ReceiveCompleted,
                 id="derived-message-deadline"),
    pytest.param(p.SettleHarnessFailureCommand("deadline", _MESSAGE.recipient, _MESSAGE.message_id,
                                              "failed", False, 2, ((1 << 63) - 1,)), p.HarnessFailureSettled,
                 id="derived-retry-deadline"),
    pytest.param(p.ReceiveMessageCommand("progress", replace(_MESSAGE, intent="progress", payload=b"{}")),
                 p.ReceiveCompleted, id="progress-via-receive"),
    pytest.param(p.FetchPendingCommand("completed", _MESSAGE.recipient, completed_turn=True),
                 p.MessagesMutationCompleted, id="completed-turn-without-candidate"),
]


@pytest.mark.parametrize("command, event_type", [
    *(pytest.param(command, event_type, id=type(command).__name__) for command, event_type in _cases()),
    *_VALUE_CASES,
])
def test_command_refusal_is_typed_and_does_not_commit(authority, command, event_type, tmp_path):
    facade, coordinator, _, events = authority
    first = coordinator._cell.snapshot()
    version = facade.version
    if isinstance(command, (p.RetryDueCommand, p.RetryCustodyCommand, p.PruneInboxCommand, p.PruneOutboxCommand)):
        command = replace(command, generation=first.generation, version=version)
    with closing(sqlite3.connect(tmp_path / "inbox.sqlite3")) as observer:
        before = tuple(observer.iterdump())
        with pytest.raises(RequestPortError) as rejected:
            coordinator.call(command, event_type, timeout=2)
        assert rejected.value.code == _CODE
        assert tuple(observer.iterdump()) == before
    verdict = next(item for item in events.snapshot() if isinstance(item, PortCommandRejected))
    assert (verdict.code, verdict.generation, verdict.version) == (_CODE, first.generation, version)
    assert facade.version == version
    assert facade.generation == first.generation
    assert coordinator._cell.snapshot().failures_in_window == first.failures_in_window
    assert facade.receive(_message("accepted-next"), now_ms=10).accepted


_PARSED = replace(_MESSAGE, payload=PARSED_PAYLOAD)
_PARSED_CASES = [
    (p.SubmitMessageCommand("parsed", _PARSED), p.SubmissionCompleted, "message.payload"),
    (p.ReceiveMessageCommand("parsed", _PARSED), p.ReceiveCompleted, "message.payload"),
    (p.HandOnMessageCommand("parsed", _PARSED, _MESSAGE), p.ReceiveCompleted, "source.payload"),
    (p.HandOnMessageCommand("parsed", _MESSAGE, _PARSED), p.ReceiveCompleted, "successor.payload"),
    (p.AcceptCustodyCommand("parsed", _PARSED, "mailbox"), p.AcknowledgeCompleted, "message.payload"),
    (p.ReceiveSystemNoticeCommand("parsed", _PARSED), p.BoolMutationCompleted, "notice.payload"),
    (p.ReceiveProgressCommand("parsed", _PARSED), p.BoolMutationCompleted, "message.payload"),
    (p.CompleteReplyReminderCommand("parsed", "e", replace(_PARSED, intent="system")),
     p.BoolMutationCompleted, "notice.payload"),
]


def test_payload_cases_cover_all_commands_with_a_message():
    carriers = {type(command) for command, _ in _cases()
                if any(isinstance(getattr(command, item.name), type(_MESSAGE)) for item in fields(command))}
    assert {type(command) for command, _, _ in _PARSED_CASES} == carriers


@pytest.mark.parametrize("command, event_type, field", [
    pytest.param(*case, id=type(case[0]).__name__) for case in _PARSED_CASES
])
def test_json_payload_that_is_not_parsed_is_refused(
    authority, monkeypatch, tmp_path, command, event_type, field,
):
    facade, coordinator, _, _ = authority
    first, version = coordinator._cell.snapshot(), facade.version
    validate_command_content(command)
    stop_parsing(monkeypatch, PARSED_PAYLOAD)
    with pytest.raises(InboxContentInvalid) as refused:
        validate_command_content(command)
    assert (refused.value.code, refused.value.field) == (_CODE, field)
    with closing(sqlite3.connect(tmp_path / "inbox.sqlite3")) as observer:
        before = tuple(observer.iterdump())
        for _ in range(8):
            with pytest.raises(RequestPortError) as rejected:
                coordinator.call(command, event_type, timeout=2)
            assert rejected.value.code == _CODE
        assert tuple(observer.iterdump()) == before
    snapshot = coordinator._cell.snapshot()
    assert (snapshot.generation, snapshot.failures_in_window) == (first.generation, first.failures_in_window)
    assert facade.version == version
    assert facade.receive(_message("accepted-next"), now_ms=10).accepted


@pytest.mark.parametrize("payload", [
    b"[" + b"[]" * 1024, b"\xff" + b"{}" * 1024, b"plain text", b"", PARSED_PAYLOAD,
], ids=["unfinished", "not-text", "plain", "empty", "parsed"])
def test_payload_that_is_not_json_stays_valid(authority, payload):
    facade, _, _, _ = authority
    message = replace(_MESSAGE, payload=payload)
    assert facade.receive(message, now_ms=10).accepted
    assert facade.next(message.recipient).payload == payload


def test_payload_with_few_containers_is_not_parsed(monkeypatch):
    message = replace(_MESSAGE, payload=json.dumps({"message": "a" * 1_000_000}).encode())
    loads = Mock(side_effect=AssertionError("payload was parsed"))
    monkeypatch.setattr(json, "loads", loads)
    validate_message_content(message)
    loads.assert_not_called()


@pytest.mark.parametrize("repetitions", [1, 8])
@pytest.mark.parametrize("field, value", [("payload", _WRONG_TYPE), ("created_at_ms", _BIG), ("summary", chr(0xD800))])
def test_refused_content_changes_no_state(authority, tmp_path, repetitions, field, value):
    facade, coordinator, _, _ = authority
    initial = coordinator._cell.snapshot()
    version = facade.version
    with closing(sqlite3.connect(tmp_path / "inbox.sqlite3")) as observer:
        before = tuple(observer.iterdump())
        for index in range(repetitions):
            message = replace(_message(f"refused-{index}"), **{field: value})
            with pytest.raises(RequestPortError) as rejected:
                facade.receive(message, now_ms=10)
            assert rejected.value.code == _CODE
        assert tuple(observer.iterdump()) == before
    snapshot = coordinator._cell.snapshot()
    assert (snapshot.generation, snapshot.failures_in_window) == (initial.generation, initial.failures_in_window)
    assert facade.version == version
    assert facade.receive(_message("accepted-next"), now_ms=10).accepted
    assert facade.generation == initial.generation


def test_receiver_warns_once_per_command_and_field_without_logging_values(tmp_path):
    events = _Events()
    logger = Mock()
    database = tmp_path / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database, MemoryDeliveryTransport(), events, actor_host=_actor_host(),
        node_id="node-b", service_options={"logger": logger},
    )
    facade = DeliveryCustodyFacade(coordinator, database)
    refused = replace(_MESSAGE, summary=5, payload=b"sample message content")
    message_ids = [f"sample-message-{index}" for index in range(1025)]
    message_ids.append(message_ids[0])
    try:
        for index, message_id in enumerate(message_ids):
            command = p.ReceiveMessageCommand(
                f"attempt-{index}", replace(refused, message_id=message_id), now_ms=10,
            )
            with pytest.raises(RequestPortError) as rejected:
                coordinator.call(command, p.ReceiveCompleted, timeout=2)
            assert rejected.value.code == _CODE
        assert facade.receive(_message("accepted-next"), now_ms=10).accepted
        rejections = [event for event in events.snapshot() if isinstance(event, PortCommandRejected)]
        assert len(rejections) == len(message_ids)
        assert {event.code for event in rejections} == {_CODE}
        warnings = [entry for entry in logger.log.call_args_list
                    if entry.args == ("warn", "inbox.content_refused")]
        assert len(warnings) == 1
        assert warnings[0].kwargs == {"code": _CODE, "field": "message.summary"}
        assert "sample message content" not in repr(logger.mock_calls)
        assert "sample-message-" not in repr(logger.mock_calls)
    finally:
        assert coordinator.drain(2).complete


def test_handoff_wake_and_close_stay_internal(authority):
    facade, coordinator, _, _ = authority
    generation = facade.generation
    coordinator._cell.tell(ReconcileIoHandoffs("reconcile"))
    closed = coordinator.call(p.CloseInboxCommand("close"), p.InboxClosed, timeout=2)
    assert closed.generation == generation
    assert coordinator._cell.snapshot().failures_in_window == 0


def test_storage_errors_keep_their_existing_handling(authority, tmp_path):
    facade, coordinator, _, _ = authority
    with closing(sqlite3.connect(tmp_path / "inbox.sqlite3")) as observer:
        observer.execute("""CREATE TRIGGER fail_dedup_write BEFORE INSERT ON dedup
                           BEGIN SELECT RAISE(ABORT, 'forced storage failure'); END""")
        initial_generation = facade.generation
        initial_version = facade.version
        for attempt in range(1, 5):
            with pytest.raises(InboxAuthorityUnavailable, match="DELIVERY_COMMAND_FAILED"):
                facade.receive(_message(f"storage-{attempt}"), now_ms=10)
            if attempt < 4:
                _wait_until(lambda: coordinator._cell.snapshot().state is ActorState.RUNNING
                            and facade.generation == initial_generation + attempt)
            else:
                _wait_until(lambda: coordinator._cell.snapshot().state is ActorState.QUARANTINED)
            assert observer.execute("SELECT count(*) FROM inbox").fetchone() == (0,)
            assert observer.execute("SELECT count(*) FROM dedup").fetchone() == (0,)
            assert facade.version == initial_version
        with pytest.raises(InboxAuthorityUnavailable, match="admission failed"):
            facade.receive(_message("after-quarantine"), now_ms=10)
