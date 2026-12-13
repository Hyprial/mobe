"""E1: the Claude channel publishes its current run set on hello and recovery.

The refresh is an observation report to the member relay.  It rides the
carrier hello and the daemon-generation edges, so recovery needs no inbox
traffic, and a relay that refuses the method simply keeps its previous
coverage.  Coverage is read from the relay's own run ledger.

S9 decisions: the lease-TTL contact-gap and heartbeat-liveness cases and the
legacy re-registration retry were deleted with the lease; the open-turn
reconnect refresh is covered by
``member_channel/test_mcp_reports.py::test_mcp_uses_member_handshake_and_refreshes_across_daemon_replacement``.
"""

from __future__ import annotations

import time

import anyio
import pytest

from mobe.core.app.inbox_watch import Heartbeat, ListInbox, Ok, Refresh, Sleep
from mobe.core.edge.api.mcp.api import DaemonDisconnected, DaemonRequestRejected
from mobe.core.edge.api.mcp.channel.loops import _forward_turn_signals

from tests.daemon.channels.adapters.test_channel_carrier_contract import (
    _fixture,
    _pending_ids,
    _prompt,
    _seed,
    _stop,
)
from tests.daemon.channels.member_rig import HELLO, TURN_REFRESH, TURN_STARTED


def _facts(factory):  # type: ignore[no-untyped-def]
    return factory.relay.reports.snapshot()


def _whole_session(factory) -> bool:  # type: ignore[no-untyped-def]
    return factory.relay.reports.open_turns()[1]


@pytest.mark.anyio
async def test_the_first_hello_publishes_an_empty_current_run_set(tmp_path) -> None:
    app, factory, adapter, _turns, _clock = _fixture(tmp_path)
    try:
        await adapter.start()

        assert [name for name, _ in factory.frames][:2] == [HELLO, TURN_REFRESH]
        frames = factory.of(TURN_REFRESH)
        assert len(frames) == 1
        params = frames[0]
        assert params["schemaVersion"] == 1
        assert params["daemonEpoch"] == app.app.epoch
        assert params["openRuns"] == []
        assert params["seq"] == 0
        assert params["producerEpoch"] == factory.of(HELLO)[0]["producerEpoch"]
        assert params["capabilities"] == {
            "wholeSessionTurns": True,
            "preparation": True,
            "permissionWait": False,
            "producerActivity": False,
        }
        facts = _facts(factory)
        assert facts.known is True and facts.open_count == 0
        assert _whole_session(factory)
        assert factory.of("message.pending.batch") == []
        assert app.recorder.events == []
    finally:
        app.close()


@pytest.mark.anyio
async def test_reconnect_after_the_turn_ended_publishes_idle(tmp_path) -> None:
    app, factory, adapter, turns, clock = _fixture(tmp_path)
    try:
        await adapter.start()
        _prompt(turns)
        await _forward_turn_signals(adapter, turns)
        assert _facts(factory).open_count == 1
        clock["now"] += 1_000
        _stop(turns)
        await _forward_turn_signals(adapter, turns)
        assert adapter.open_turn is None

        await adapter.perform(Refresh())
        assert factory.of(TURN_REFRESH)[-1]["openRuns"] == []
        assert _facts(factory).open_count == 0
        assert _whole_session(factory)
    finally:
        app.close()


@pytest.mark.anyio
async def test_a_transport_loss_on_refresh_is_not_a_handshake_failure(
    tmp_path, monkeypatch
) -> None:
    app, factory, adapter, turns, _clock = _fixture(tmp_path)
    try:
        original = adapter._call

        async def lose_refresh(method, params, *, mutation):
            if method == TURN_REFRESH:
                raise DaemonDisconnected("channel closed")
            return await original(method, params, mutation=mutation)

        monkeypatch.setattr(adapter, "_call", lose_refresh)
        await adapter.start()
        assert adapter.started_once is True
        _prompt(turns)
        await _forward_turn_signals(adapter, turns)
        assert len(factory.of(TURN_STARTED)) == 1
    finally:
        app.close()


@pytest.mark.anyio
async def test_refresh_does_not_consume_the_pending_message(tmp_path) -> None:
    app, factory, adapter, _turns, _clock = _fixture(tmp_path)
    try:
        _seed(app, "r1", "request")
        await adapter.start()
        before = _pending_ids(app)
        await adapter.perform(Refresh())
        assert _pending_ids(app) == before == ["r1"]
        assert factory.of("message.settle_hint") == []
        assert factory.of("message.reply") == []
        assert factory.of("message.ack") == []
    finally:
        app.close()


@pytest.mark.anyio
async def test_poll_does_not_duplicate_or_wait_for_heartbeat_refresh(tmp_path, monkeypatch) -> None:
    app, factory, adapter, _turns, _clock = _fixture(tmp_path)
    try:
        await adapter.start()
        factory.replace_daemon("replacement-epoch")
        entered, release, polled = anyio.Event(), anyio.Event(), anyio.Event()
        original = adapter._call
        attempts = 0

        async def hold_snapshot(method, params, *, mutation):
            nonlocal attempts
            if method == TURN_REFRESH:
                attempts += 1
                entered.set()
                with anyio.fail_after(3):
                    await release.wait()
            return await original(method, params, mutation=mutation)

        async def poll():
            await adapter.perform(ListInbox())
            polled.set()

        monkeypatch.setattr(adapter, "_call", hold_snapshot)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(adapter.perform, Heartbeat())
            with anyio.fail_after(3):
                await entered.wait()
            tasks.start_soon(poll)
            with anyio.move_on_after(0.2):
                await polled.wait()
            poll_completed_during_snapshot = polled.is_set()
            release.set()
        assert attempts == 1
        assert poll_completed_during_snapshot
        await _drive_poll(adapter, actions=20)
        assert len(factory.of(TURN_REFRESH)) == 2
        assert factory.of(TURN_REFRESH)[-1]["daemonEpoch"] == "replacement-epoch"
        assert _facts(factory).known and _whole_session(factory)
    finally:
        app.close()


@pytest.mark.anyio
@pytest.mark.parametrize("rejected", [False, True])
async def test_old_flight_cannot_settle_or_refuse_new_epoch(tmp_path, monkeypatch, rejected) -> None:
    app, factory, adapter, _turns, _clock = _fixture(tmp_path)
    try:
        await adapter.start()
        entered, release = anyio.Event(), anyio.Event()
        adapter._turn_refresh_epoch = "previous-epoch"
        original = adapter._call
        attempts = 0

        async def delayed(method, params, *, mutation):
            nonlocal attempts
            if method == TURN_REFRESH:
                attempts += 1
                if attempts == 1:
                    entered.set()
                    with anyio.fail_after(3):
                        await release.wait()
                    if rejected:
                        raise DaemonRequestRejected("METHOD_NOT_FOUND", "old epoch")
            return await original(method, params, mutation=mutation)

        monkeypatch.setattr(adapter, "_call", delayed)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(adapter.refresh_turns)
            with anyio.fail_after(3):
                await entered.wait()
                await adapter.perform(Refresh())
            attempts_before_release = attempts
            release.set()
        assert attempts_before_release == 1
        assert adapter._turn_refresh_owed
        assert not adapter._turn_refresh_unsupported
        await adapter.perform(Heartbeat())
        assert attempts == 2
        assert not adapter._turn_refresh_owed
    finally:
        app.close()


@pytest.mark.anyio
@pytest.mark.parametrize("code", ["INVALID_CHANNEL_LEASE", "CHANNEL_LIVENESS_UNAVAILABLE"])
async def test_retired_refresh_refusal_is_owed_until_next_contact(tmp_path, monkeypatch, code):
    app, factory, adapter, _turns, _clock = _fixture(tmp_path)
    try:
        await adapter.start()
        original = adapter._call
        attempts = 0

        async def refuse_once(method, params, *, mutation):
            nonlocal attempts
            if method == TURN_REFRESH:
                attempts += 1
                if attempts == 1:
                    raise DaemonRequestRejected(code, "unrecognized refresh refusal")
            return await original(method, params, mutation=mutation)

        monkeypatch.setattr(adapter, "_call", refuse_once)
        assert not await adapter.refresh_turns()
        assert adapter._turn_refresh_owed
        assert not adapter._turn_refresh_unsupported
        assert attempts == 1
        await adapter.perform(Heartbeat())
        assert attempts == 2
        assert not adapter._turn_refresh_owed
        await adapter.perform(Heartbeat())
        assert attempts == 2
        assert factory.of("message.pending.batch") == []
    finally:
        app.close()


@pytest.mark.anyio
async def test_stale_daemon_epoch_refusal_keeps_refresh_owed(tmp_path, monkeypatch):
    app, factory, adapter, _turns, _clock = _fixture(tmp_path)
    try:
        await adapter.start()
        client = factory.rig.client
        original = client.report
        attempts = 0

        async def stale_once(owner, method, params, *, mutation):
            nonlocal attempts
            if method == TURN_REFRESH:
                attempts += 1
                if attempts == 1:
                    params = {**params, "daemonEpoch": "old-epoch"}
            return await original(owner, method, params, mutation=mutation)

        monkeypatch.setattr(client, "report", stale_once)
        assert not await adapter.refresh_turns()
        assert adapter._turn_refresh_owed
        await adapter.perform(Heartbeat())
        assert attempts == 2
        assert not adapter._turn_refresh_owed
        assert factory.of(TURN_REFRESH)[-2]["daemonEpoch"] == "old-epoch"
        assert factory.of(TURN_REFRESH)[-1]["daemonEpoch"] == app.app.epoch
        assert factory.of("message.pending.batch") == []
    finally:
        app.close()


async def _drive_poll(adapter, *, actions: int) -> None:
    """Drive the real poll state machine like the shipped poll lane."""

    adapter.watch.use_wait = False
    now = int(time.monotonic() * 1_000)
    for _ in range(actions):
        action = adapter.watch.poll_next(now)
        now += 500
        if isinstance(action, Sleep):
            continue
        outcome = await adapter.perform(action)
        adapter.watch.poll_done(action, outcome, now)


@pytest.mark.anyio
async def test_a_lost_initial_refresh_is_recovered_without_a_new_epoch(
    tmp_path,
) -> None:
    """Both client attempts fail at the hello; the next contact recovers."""

    app, factory, adapter, _turns, _clock = _fixture(tmp_path)
    try:
        factory.fail_once[TURN_REFRESH] = 2
        await adapter.start()
        assert adapter.started_once
        assert len(factory.of(HELLO)) == 1
        assert len(factory.of(TURN_REFRESH)) == 3
        assert _whole_session(factory)
        assert factory.of("message.pending.batch") == []
    finally:
        app.close()


@pytest.mark.anyio
async def test_a_transient_refresh_loss_is_retried_then_settles(
    tmp_path,
) -> None:
    app, factory, adapter, _turns, _clock = _fixture(tmp_path)
    try:
        await adapter.start()
        settled = len(factory.of(TURN_REFRESH))
        factory.fail_once[TURN_REFRESH] = 2
        await adapter.perform(Refresh())
        assert len(factory.of(TURN_REFRESH)) == settled + 2

        await _drive_poll(adapter, actions=20)
        assert len(factory.of(TURN_REFRESH)) == settled + 3
        assert _whole_session(factory)

        await _drive_poll(adapter, actions=20)
        assert len(factory.of(TURN_REFRESH)) == settled + 3
        assert factory.of("message.pending.batch") == []
    finally:
        app.close()


@pytest.mark.anyio
@pytest.mark.parametrize("code", ["METHOD_NOT_FOUND", "INVALID_ARGUMENT"])
async def test_a_refused_refresh_is_cached_and_never_breaks_hello_or_turns(
    tmp_path, code
) -> None:
    app, factory, adapter, turns, clock = _fixture(tmp_path)
    try:
        original = adapter._call
        attempts = {"count": 0}

        async def refuse(method, params, *, mutation):
            if method == TURN_REFRESH:
                attempts["count"] += 1
                raise DaemonRequestRejected(code, "relay refuses the refresh")
            return await original(method, params, mutation=mutation)

        adapter._call = refuse
        try:
            outcome = await adapter.perform(Refresh())
            assert isinstance(outcome, Ok) and outcome.response["ready"]
            await adapter.start()
            await _drive_poll(adapter, actions=20)
            assert attempts["count"] == 1
            assert adapter._turn_refresh_unsupported

            _prompt(turns)
            await _forward_turn_signals(adapter, turns)
            clock["now"] += 1_000
            _stop(turns)
            await _forward_turn_signals(adapter, turns)
        finally:
            adapter._call = original
        assert app.recorder.wait_for(
            lambda: len(app.recorder.of("turn.completed")) == 1
        )
        assert len(factory.of(TURN_STARTED)) == 1
        assert attempts["count"] == 1
        assert factory.of(TURN_REFRESH) == []
    finally:
        app.close()
