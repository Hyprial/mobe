"""Independent E1b regression probes; no production runtime access.

S9 decisions: the contact-gap sequence probe and the same-generation heartbeat
recovery probe pinned lease liveness and were deleted with it.  The Claude
unsupported-cache probe runs in member mode: a new relay generation confirmed
by a hello clears the cache.  The Pi probe runs the Pi extension in member
mode, which keeps no refusal cache: a refused refresh stays owed, and after a
new daemon epoch the refresh is published at that epoch.
"""
import time

import pytest

from mobe.core.app.inbox_watch import Sleep
from mobe.core.edge.api.mcp.api import DaemonRequestRejected
from tests.daemon.channels.adapters.test_channel_carrier_contract import _fixture
from tests.daemon.channels.member_rig import HELLO, TURN_REFRESH


@pytest.mark.anyio
async def test_unsupported_cache_expires_on_a_new_relay_generation(tmp_path):
    app, factory, adapter, turns, clock = _fixture(tmp_path)
    state = {"epoch": "old"}
    factory.replace_daemon("old")
    original = adapter._call

    async def rolling_upgrade(method, params, *, mutation):
        if method == TURN_REFRESH and state["epoch"] == "old":
            raise DaemonRequestRejected("METHOD_NOT_FOUND", "old daemon")
        answer = await original(method, params, mutation=mutation)
        if method.startswith("message."):
            return {**answer, "daemonEpoch": state["epoch"]}
        return answer

    adapter._call = rolling_upgrade
    try:
        await adapter.start()
        assert adapter.watch.daemon_epoch == "old"
        assert adapter._turn_refresh_unsupported
        assert not factory.of(TURN_REFRESH)
        hellos = len(factory.of(HELLO))
        state["epoch"] = "new"
        factory.replace_daemon("new")
        adapter.watch.use_wait = False
        now = int(time.monotonic() * 1000)
        for now in range(now, now + 60000, 500):
            action = adapter.watch.poll_next(now)
            if not isinstance(action, Sleep):
                outcome = await adapter.perform(action)
                adapter.watch.poll_done(action, outcome, now)
        assert adapter.watch.daemon_epoch == "new"
        assert len(factory.of(HELLO)) > hellos
        assert not adapter._turn_refresh_unsupported
        refreshed = factory.of(TURN_REFRESH)
        assert refreshed, "cache survived a confirmed new generation"
        assert refreshed[-1]["daemonEpoch"] == "new"
    finally:
        adapter._call = original
        app.close()


def test_pi_unsupported_cache_expires_on_new_daemon_epoch(tmp_path):
    from tests.daemon.harnesses.pi.extension._pi_attach_support import (
        SDK_AVAILABLE, TURN_REFRESH, carrier_for,
    )
    from tests.daemon.harnesses.pi.extension.test_pi_turn_refresh_extension import _wait_until

    assert SDK_AVAILABLE, "Pi protocol rig unavailable; report BLOCKED, not PASS"
    with carrier_for(tmp_path) as carrier:
        carrier.daemon.fail_next(TURN_REFRESH, "METHOD_NOT_FOUND")
        carrier.command({"cmd": "start"})
        carrier.wait_for_frames(TURN_REFRESH, 1)
        _wait_until(lambda: bool(carrier.daemon.refreshes_at("epoch-1")))
        carrier.daemon.epoch = "epoch-2"
        _wait_until(lambda: bool(carrier.daemon.refreshes_at("epoch-2")))
        polls = len(carrier.daemon.frames_for("message.pending.list"))
        _wait_until(lambda: len(carrier.daemon.frames_for("message.pending.list")) >= polls + 8)
        assert len(carrier.daemon.frames_for(TURN_REFRESH)) >= 3
        assert not [m for m in carrier.daemon.methods() if m.startswith("session.")]
