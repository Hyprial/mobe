"""UA2b items 5 and 6: the recorder's observer retries without rescanning.

Item 5: a failed acknowledgement (a refusal, or the daemon still restoring)
is remembered by row and retried on later passes; no pass rescans the inbox
feed from position 0, and the failures count toward the recorder's backoff.

The observer waits for the serving UID binding, not a hidden Agent. A temporary
loss of that binding does not acknowledge a row or exhaust its retry budget.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from mobe.kernel import ipc_errors
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET,
    boot_with_bound_owner,
    operator_send,
    pin_owner,
)
from tests.support.golden.app import ALPHA, OWNER_USER, golden_daemon as golden_daemon


def _reply(app, message_id: str) -> str:
    from tests.daemon.acceptance.acceptance_support import session

    return app.handle("message.reply", {
        **session(ALPHA), "messageId": message_id, "message": "answer", "summary": "answer",
    })["replyMessageId"]


def _question(app, key):
    return operator_send(app, ALPHA, key, sender=BOUND_TARGET)["messageId"]


def _pending(app) -> list[str]:
    return [m.message_id for m in app._inbox.pending_messages(BOUND_TARGET)]


def _drain(recorder) -> None:
    for _ in range(16):
        if not recorder.run_once().more:
            return


def _feed_reads(monkeypatch, recorder) -> list[tuple[str, int]]:
    reads: list[tuple[str, int]] = []
    feed = recorder._feed
    real = feed.interaction_rows_after

    def spy(source, after, **kwargs):
        reads.append((source, after))
        return real(source, after, **kwargs)

    monkeypatch.setattr(feed, "interaction_rows_after", spy)
    return reads


def test_a_failing_ack_is_retried_by_row_with_backoff_and_no_rescan(
    golden_daemon, monkeypatch
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app, recorder = booted.app, booted.recorder
    _drain(recorder)
    reply_id = _reply(app, _question(app, "restoring-ack"))
    real_handle = app.handle
    refusals: list[str] = []

    def restoring_twice(method, params, **kwargs):
        if method == "message.ack" and len(refusals) < 2:
            refusals.append(params["messageId"])
            raise ipc_errors.DaemonRestoringError("restoring")
        return real_handle(method, params, **kwargs)

    monkeypatch.setattr(app, "handle", restoring_twice)

    first = recorder.run_once()
    assert refusals == [reply_id]
    assert first.failed is True and recorder.failures == 1
    reads = _feed_reads(monkeypatch, recorder)
    second = recorder.run_once()
    assert refusals == [reply_id, reply_id]
    assert second.failed is True and recorder.failures == 2
    third = recorder.run_once()

    assert third.failed is False and recorder.failures == 0
    assert _pending(app) == []
    assert all(after > 0 for _, after in reads), reads


def test_a_row_acknowledged_elsewhere_is_dropped_from_the_retry(
    golden_daemon, monkeypatch
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app, recorder = booted.app, booted.recorder
    _drain(recorder)
    reply_id = _reply(app, _question(app, "acked-elsewhere"))
    real_handle = app.handle
    acks: list[str] = []

    def refuse(method, params, **kwargs):
        if method == "message.ack":
            acks.append(params["messageId"])
            return {"ok": False, "messageId": params["messageId"], "acknowledged": False}
        return real_handle(method, params, **kwargs)

    monkeypatch.setattr(app, "handle", refuse)
    assert recorder.run_once().failed is True
    real_handle("message.ack", {"from": BOUND_TARGET, "messageId": reply_id},
                _trusted_message_origin="daemon")

    assert recorder.run_once().failed is False
    assert recorder.run_once().failed is False
    assert acks == [reply_id]


def test_replay_waits_until_the_principal_is_known(golden_daemon, monkeypatch) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app, recorder = booted.app, booted.recorder
    observer = recorder._observer
    monkeypatch.setattr(recorder, "_observer", None)
    reply_id = _reply(app, _question(app, "early-replay"))
    _drain(recorder)
    assert _pending(app) == [reply_id]
    monkeypatch.setattr(recorder, "_observer", observer)
    monkeypatch.setattr(recorder, "_replayed", False)
    with monkeypatch.context() as lost:
        lost.setattr(app, "user_issuer", None)
        recorder.run_once()
        assert _pending(app) == [reply_id]
        assert not recorder._replayed
    recorder.run_once()
    assert recorder._replayed
    reads = _feed_reads(monkeypatch, recorder)
    recorder.run_once()
    assert all(after > 0 for _, after in reads), reads
    assert _pending(app) == []


def _log_events(monkeypatch, recorder) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        recorder, "_log", lambda level, event, **fields: events.append((event, fields))
    )
    return events


def test_a_permanently_refused_ack_gives_up_after_the_attempt_cap(
    golden_daemon, monkeypatch
) -> None:
    from mobe.core.domain.messaging.conversations.record import recorder as recorder_module

    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app, recorder = booted.app, booted.recorder
    _drain(recorder)
    reply_id = _reply(app, _question(app, "never-acked"))
    real_handle = app.handle
    acks: list[str] = []

    def refuse(method, params, **kwargs):
        if method == "message.ack":
            acks.append(params["messageId"])
            return {"ok": False, "messageId": params["messageId"], "acknowledged": False}
        return real_handle(method, params, **kwargs)

    monkeypatch.setattr(app, "handle", refuse)
    events = _log_events(monkeypatch, recorder)
    cap = recorder_module.OBSERVER_ATTEMPT_MAX

    for _ in range(cap + 3):
        recorder.run_once()

    assert acks == [reply_id] * cap
    assert not recorder._observe_retry
    [(_, fields)] = [item for item in events if item[0] == "conversation.observer_gave_up"]
    assert fields["attempts"] == cap
    assert _pending(app) == [reply_id]
    assert recorder.run_once().failed is False


def test_a_long_restore_does_not_use_up_the_attempt_cap(golden_daemon, monkeypatch) -> None:
    from mobe.core.domain.messaging.conversations.record import recorder as recorder_module

    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app, recorder = booted.app, booted.recorder
    _drain(recorder)
    reply_id = _reply(app, _question(app, "long-restore"))
    real_handle = app.handle
    restoring = recorder_module.OBSERVER_ATTEMPT_MAX + 3
    refusals: list[str] = []

    def restoring_for_a_while(method, params, **kwargs):
        if method == "message.ack" and len(refusals) < restoring:
            refusals.append(params["messageId"])
            raise ipc_errors.DaemonRestoringError("restoring")
        return real_handle(method, params, **kwargs)

    monkeypatch.setattr(app, "handle", restoring_for_a_while)

    for _ in range(restoring + 1):
        recorder.run_once()

    assert refusals == [reply_id] * restoring
    assert _pending(app) == []


@pytest.mark.parametrize("receipt", ["legacy", "other-uid", "placeholder", "sender-copy"])
def test_recorder_never_acknowledges_unowned_or_incomplete_rows(golden_daemon, monkeypatch, receipt):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app, recorder = booted.app, booted.recorder
    message_id = _reply(app, _question(app, "inspect-before-ack"))
    page = app._inbox.interaction_rows_after("inbox", 0, limit=32)
    row, = (item for item in page.rows if item.message.message_id == message_id)
    if receipt in {"legacy", "other-uid"}:
        recipient = OWNER_USER if receipt == "legacy" else "user:u.ou_" + "d" * 32
        row = replace(row, message=replace(row.message, recipient=recipient))
    elif receipt == "sender-copy":
        row = replace(row, source="sender_copies")
    with monkeypatch.context() as unused:
        unused.setattr(app, "handle", lambda *a, **kw: pytest.fail("unexpected ack"))
        recorder._observer.recorded(row, intact=receipt != "placeholder")
    assert _pending(app) == [message_id]


def test_binding_recovery_finds_pending_rows_evicted_from_the_bounded_retry_buffer(golden_daemon, monkeypatch):
    from mobe.core.domain.messaging.conversations.record import recorder as recorder_module

    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app, recorder = booted.app, booted.recorder
    _drain(recorder)
    ids = {_reply(app, _question(app, key)) for key in ("before-logout-a", "before-logout-b")}
    monkeypatch.setattr(recorder_module, "OBSERVER_RETRY_MAX", 1)
    with monkeypatch.context() as lost:
        lost.setattr(app, "user_issuer", None)
        recorder.run_once()
        assert len(recorder._observe_retry) <= 1
        assert set(_pending(app)) == ids
    _drain(recorder)
    assert _pending(app) == []
    assert not recorder._observe_retry and recorder._replayed


def test_binding_lost_at_ack_leaves_intact_row_pending_until_binding_returns(golden_daemon, monkeypatch):
    from mobe.core.domain.messaging.conversations.record.recorder import OBSERVER_ATTEMPT_MAX

    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app, recorder = booted.app, booted.recorder
    _drain(recorder)
    reply_id = _reply(app, _question(app, "logout-at-ack"))
    original = app.handle

    def logout_at_ack(method, params, **kwargs):
        if method == "message.ack":
            with monkeypatch.context() as lost:
                lost.setattr(app, "user_issuer", None)
                return original(method, params, **kwargs)
        return original(method, params, **kwargs)

    with monkeypatch.context() as change:
        change.setattr(app, "handle", logout_at_ack)
        events = _log_events(change, recorder)
        for _ in range(OBSERVER_ATTEMPT_MAX + 1):
            assert recorder.run_once().failed
            assert _pending(app) == [reply_id]
        assert not any(event == "conversation.observer_gave_up" for event, _ in events)
    _drain(recorder)
    assert _pending(app) == []


def test_already_recording_recorder_retains_an_intact_row_across_binding_loss(golden_daemon, monkeypatch):
    from mobe.core.domain.messaging.conversations.record.recorder import OBSERVER_ATTEMPT_MAX

    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app, recorder = booted.app, booted.recorder
    _drain(recorder)
    reply_id = _reply(app, _question(app, "lose-binding"))
    settings = pin_owner(app, monkeypatch)
    original = settings.read_bytes()
    settings.write_text("{}")
    events = _log_events(monkeypatch, recorder)
    for _ in range(OBSERVER_ATTEMPT_MAX + 2):
        recorder.run_once()
        assert _pending(app) == [reply_id]
    assert not any(event == "conversation.observer_gave_up" for event, _ in events)
    reads = _feed_reads(monkeypatch, recorder)
    settings.write_bytes(original)
    _drain(recorder)
    assert _pending(app) == []
    assert all(after > 0 for _, after in reads), reads
