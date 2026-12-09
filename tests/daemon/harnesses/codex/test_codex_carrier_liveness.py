"""Codex member carrier liveness on a fake clock.

Decisions (S9): the carrier runs in member mode only, so its liveness is the
private member refresh (hello plus ``agent.member.turn.refresh``), not the
legacy ``session.register``/``session.heartbeat`` lease on a real daemon. The
legacy tests that pinned heartbeat TTL, heartbeat scheduling, re-register
fencing, supersession and the stale-heartbeat stop were removed with that
branch. Two guarantees stay: a refused refresh is retried with backoff while
listing goes on (G9), and a stopped carrier sends nothing more.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from mobe.kernel.impl.contracts.channels.channel import CHANNEL_HEARTBEAT_INTERVAL_SECONDS
from tests.daemon.harnesses.codex.whole_terminal.support import MemberReports, member_carrier

ACTOR = "agent:probe:isolated:codex-probe"
REF = "isolated-codex-thread"
REFRESH = "agent.member.turn.refresh"


class _Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class _FakeServer:
    pid = 424242

    def start_turn(self, _prompt, **_):
        raise AssertionError("an empty-inbox liveness test must not run an AI turn")


class _Rig:
    def __init__(self, root: Path):
        self.clock = _Clock()
        self.calls = []
        self.reports = MemberReports()
        self.carrier = member_carrier(
            _FakeServer(), actor=ACTOR, session_ref=REF, daemon_request=self.request,
            reports=self.record, state_path=root / "carrier.sqlite3", clock=self.clock,
        )

    def record(self, method, params):
        self.calls.append((self.clock.now, method, dict(params)))
        return self.reports(method, params)

    def request(self, method, params):
        self.calls.append((self.clock.now, method, dict(params)))
        assert method == "message.pending.list", method
        return {"ok": True, "messages": []}

    def methods(self):
        return [method for _time, method, _params in self.calls]

    def stop_carrier(self):
        if self.carrier is None:
            return
        self.carrier._stop.set()
        self.carrier.start()
        self.carrier.stop()


@pytest.fixture
def rig(tmp_path):
    value = _Rig(tmp_path)
    try:
        yield value
    finally:
        value.stop_carrier()


def test_stopped_codex_carrier_sends_no_more_reports_or_polls(rig):
    rig.carrier._poll_once()
    assert REFRESH in rig.methods()
    carrier = rig.carrier
    rig.stop_carrier()
    rig.carrier = None
    before = list(rig.calls)
    rig.clock.now += CHANNEL_HEARTBEAT_INTERVAL_SECONDS * 30
    carrier._poll_once()
    assert rig.calls == before


class _AdvancingStop:
    """Drive the actual poll loop and its backoff without wall-clock sleep."""

    def __init__(self, clock, until):
        self.clock = clock
        self.until = until
        self.stopped = False

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, seconds):
        self.clock.now = round(self.clock.now + seconds, 6)
        if self.clock.now >= self.until:
            self.set()
        return self.stopped


@pytest.mark.parametrize("phase", ("initial-refresh", "restart-refresh"))
def test_failed_refresh_is_throttled_and_recovers_in_real_poll_loop(rig, phase):
    carrier = rig.carrier
    if phase == "restart-refresh":
        carrier._poll_once()
        rig.clock.now += CHANNEL_HEARTBEAT_INTERVAL_SECONDS
    rig.calls.clear()
    started = rig.clock.now
    attempts, failures, successes, logs, actions, restarted = [], [], [], [], [], []
    request_watch = carrier._request_watch

    def watch(action):
        actions.append(type(action).__name__)
        return request_watch(action)

    def refresh(params):
        if actions[-1] == "Heartbeat":
            if phase == "restart-refresh" and not restarted:
                restarted.append(rig.clock.now)
                raise RuntimeError("STALE_DAEMON_GENERATION: daemon restarted")
            return {"ok": True, "applied": True}
        attempts.append(rig.clock.now)
        if rig.clock.now < started + 2 * CHANNEL_HEARTBEAT_INTERVAL_SECONDS:
            failures.append(rig.clock.now)
            raise RuntimeError("DAEMON_RESTORING: controlled fast refusal")
        successes.append(rig.clock.now)
        return {"ok": True, "applied": True}

    rig.reports.script[REFRESH] = refresh
    carrier._request_watch = watch
    carrier._log = lambda level, event, **fields: logs.append((level, event, fields))
    carrier.poll_seconds = .05
    carrier._stop = _AdvancingStop(rig.clock, started + 3.25)
    carrier._poll_main()

    assert len(attempts) >= 3
    assert all(later - earlier >= carrier.poll_seconds - 1e-6
               for earlier, later in zip(attempts, attempts[1:])), attempts
    assert failures == [attempt for attempt in attempts if attempt < started + 2]
    assert successes and successes[0] >= started + 2
    visible_failures = [fields for level, _event, fields in logs
                        if level == "error" and "DAEMON_RESTORING" in fields.get("error", "")]
    assert len(visible_failures) == len(failures)
    assert any(time < successes[0] for time, method, _params in rig.calls
               if method == "message.pending.list")
    if phase == "restart-refresh":
        assert restarted == [started]
        assert attempts[0] == started
