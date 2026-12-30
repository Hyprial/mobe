"""A post-handover first list can see both the new daemon and its first mail."""

import pytest

from mobe.core.edge.api.mcp import ClaudeChannelAdapter, ClaudeChannelDriver, StatelessDaemonProxy, WakeCoordinator
from tests.daemon.channels.member_rig import FakeMemberReports
from ..test_mcp_channel import FakeFactory, RecordingChannel, batch_answer, wake_targets


@pytest.mark.anyio
@pytest.mark.parametrize("fresh", [True, False], ids=["first-seen-after-restart", "unsettled-before-restart"])
@pytest.mark.parametrize("heartbeat", [False, True], ids=["poll", "heartbeat"])
async def test_new_epoch_announces_each_batch_only_once(fresh, heartbeat, monkeypatch):
    pending = [{"messageId": "letter", "deliveryId": "my-copy"}]
    old = {"ok": True, "messages": [] if fresh else pending, "daemonEpoch": "old"}
    new = {"ok": True, "messages": pending, "daemonEpoch": "new"}
    prior = {**batch_answer(pending), "daemonEpoch": "old"}
    batch = {**batch_answer(pending), "daemonEpoch": "new"}
    factory = FakeFactory([
        old, *([] if fresh else [prior]),
        new, *([batch] if fresh else []), new, batch,
    ])
    reports = FakeMemberReports(daemon_epoch="old")
    channel = RecordingChannel()
    adapter = ClaudeChannelAdapter(
        StatelessDaemonProxy(factory), WakeCoordinator(wake_targets(), ClaudeChannelDriver(channel)),
        actor="alice", session_ref="session-1", cwd="/work/alice", command=("claude",), member_reports=reports,
    )
    await adapter.start()
    before = len(channel.notifications)
    assert before == int(not fresh)
    reports.daemon_epoch = "new"
    real_call = adapter._tool_call

    async def interleaved(method, params, *, mutation):
        if method == "message.pending.batch" and adapter.watch.refresh_owed and heartbeat:
            action = adapter.watch.heartbeat_next(10**12)
            adapter.watch.heartbeat_done(action, await adapter.perform(action), 10**12)
        return await real_call(method, params, mutation=mutation)

    monkeypatch.setattr(adapter, "_tool_call", interleaved)
    await adapter.poll_once()
    if heartbeat and fresh:
        await adapter.poll_once()
    assert len(channel.notifications) == before + 1
    assert channel.notifications[-1][1]["meta"] == {"delivery_id": "batch-1"}
    assert adapter.coordinator.pending_count == 1
