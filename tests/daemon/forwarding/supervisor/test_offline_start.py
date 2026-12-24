"""A start without a network waits for it instead of spending the restart budget.

The supervisor cases drive the real scheduler with recorded timers, once with
the lock-owned state and once with the state actor the daemon uses. The daemon
cases run the subprocess fixture, whose ``up`` answers RELAY_MAP_UNREACHABLE,
or the code written in it, while the marker file exists (#2766).
"""

from __future__ import annotations

import json
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.bootstrap.discovery import ForwardingEndpoints
from mobe.core.edge.api.request_catalog.maintenance.status import daemon_status
from mobe.core.edge.services.forwarding import (
    ForwardingSidecarController,
    ForwardingSidecarError,
    ForwardingSidecarSupervisor,
)
from mobe.kernel import GenerationScheduler
from tests.daemon.forwarding.review.test_forwarding_review_fixes import (
    _app,
    _drive_reconcile_until,
    _terminate_sidecar,
    _watch,
)
from tests.daemon.forwarding.supervisor.test_forwarding_supervisor import (
    _Controller,
    _slots,
    _TimerRecorder,
)
from tests.daemon.forwarding.sidecar.test_forwarding_sidecar_controller import FIXTURE, _up
from tests.support.runtime._owned_applications import owned_applications as owned_applications

OFFLINE = "RELAY_MAP_UNREACHABLE"
UNTRUSTED = "RELAY_MAP_UNTRUSTED"
BROKEN = "START_FAILED"
WAITING = "zenoh.forwarding.waiting_network"
BACK = "zenoh.forwarding.network_back"


class _Starts:
    """Answers each start with the next scripted error code, then succeeds."""

    def __init__(self, *codes: str) -> None:
        self.codes = list(codes)
        self.calls = 0
        self.exits: list[Any] = []

    def __call__(self, _environ: Any, on_exit: Any) -> _Controller:
        self.calls += 1
        self.exits.append(on_exit)
        if self.codes:
            code = self.codes.pop(0)
            raise ForwardingSidecarError(f"start answered {code}", code=code, details={"relayMapHost": "relay.example"})
        return _Controller()


@pytest.fixture(params=["lock", "actor"])
def supervise(request: pytest.FixtureRequest, actor_host: Any):
    host = actor_host if request.param == "actor" else None
    built: list[ForwardingSidecarSupervisor] = []

    def build(starts: _Starts):
        events: list[str] = []
        timers = _TimerRecorder()
        supervisor = ForwardingSidecarSupervisor(
            {},
            event_log=lambda _level, event, **_fields: events.append(event),
            controller_factory=starts,
            scheduler=GenerationScheduler(timer_factory=timers),
            jitter_source=lambda: 0.5,
            slots=_slots,
            endpoints_factory=ForwardingEndpoints,
            **({"own_io": True, "actor_host": host} if host is not None else {}),
        )
        built.append(supervisor)
        return supervisor, timers, events

    yield build
    for supervisor in built:
        supervisor.close()


def _delays(timers: _TimerRecorder) -> list[float]:
    return [timer.delay for timer in timers.timers]


def test_offline_starts_are_never_counted_and_slow_down_to_a_minute(supervise) -> None:
    starts = _Starts(*[OFFLINE] * 20)
    supervisor, timers, events = supervise(starts)
    assert supervisor.ensure_started() is None
    for attempt in range(20):
        assert supervisor.state == "waiting-network"
        assert supervisor.failures == 0
        assert len(timers.timers) == attempt + 1
        timers.timers[-1].fire()

    assert starts.calls == 21
    assert _delays(timers) == [5.0, 10.0, 20.0, 40.0] + [60.0] * 16
    assert supervisor.state == "running"
    assert supervisor.failures == 0
    assert events == [WAITING, BACK]


def test_a_changed_cause_is_told_and_logged_without_starting_over(supervise) -> None:
    starts = _Starts(OFFLINE, OFFLINE, UNTRUSTED, UNTRUSTED, OFFLINE, UNTRUSTED)
    supervisor, timers, events = supervise(starts)
    assert supervisor.network_wait is None
    supervisor.ensure_started()

    def told() -> tuple[str, str, int]:
        assert supervisor.network_wait.host == "relay.example"
        return supervisor.state, supervisor.network_wait.cause, events.count(WAITING)

    seen = [told()]
    for _ in range(5):
        timers.timers[-1].fire()
        seen.append(told())
    assert seen == [
        ("waiting-network", "waiting", 1), ("waiting-network", "waiting", 1),
        ("waiting-network", "untrusted", 2), ("waiting-network", "untrusted", 2),
        ("waiting-network", "waiting", 3), ("waiting-network", "untrusted", 4),
    ]
    assert _delays(timers) == [5.0, 10.0, 20.0, 40.0, 60.0, 60.0]
    assert supervisor.failures == 0
    timers.timers[-1].fire()
    assert supervisor.state == "running"
    assert supervisor.network_wait is None
    assert events.count(BACK) == 1


def test_the_delay_starts_over_after_a_successful_start(supervise) -> None:
    starts = _Starts(OFFLINE, OFFLINE, OFFLINE)
    supervisor, timers, events = supervise(starts)
    supervisor.ensure_started()
    for _ in range(3):
        timers.timers[-1].fire()
    assert supervisor.state == "running"

    starts.codes = [OFFLINE]
    starts.exits[-1](1)
    timers.timers[-1].fire()
    assert supervisor.state == "waiting-network"
    assert timers.timers[-1].delay == 5.0
    assert supervisor.failures == 1
    timers.timers[-1].fire()
    assert supervisor.state == "running"
    assert events.count(WAITING) == events.count(BACK) == 2


def test_a_broken_configuration_still_stops_at_the_third_failure(supervise) -> None:
    starts = _Starts(*[BROKEN] * 4)
    supervisor, timers, events = supervise(starts)
    supervisor.ensure_started()
    timers.timers[-1].fire()
    timers.timers[-1].fire()
    assert starts.calls == 3
    assert len(timers.timers) == 2
    assert supervisor.state == "failed"
    assert events[-1] == "zenoh.forwarding.failed"


def test_waiting_between_failures_takes_none_of_the_budget(supervise) -> None:
    starts = _Starts(OFFLINE, BROKEN, OFFLINE, OFFLINE, BROKEN, OFFLINE, BROKEN)
    supervisor, timers, events = supervise(starts)
    supervisor.ensure_started()
    seen = [(supervisor.state, supervisor.failures)]
    for _ in range(6):
        timers.timers[-1].fire()
        seen.append((supervisor.state, supervisor.failures))
    assert seen == [
        ("waiting-network", 0), ("restarting", 1),
        ("waiting-network", 1), ("waiting-network", 1), ("restarting", 2),
        ("waiting-network", 2), ("failed", 3),
    ]
    assert len(timers.timers) == 6
    assert events.count(WAITING) == 3


def test_closing_while_waiting_starts_nothing_more(supervise) -> None:
    starts = _Starts(*[OFFLINE] * 3)
    supervisor, timers, _events = supervise(starts)
    supervisor.ensure_started()
    supervisor.close()
    timers.timers[-1].fire()
    assert starts.calls == 1
    assert len(timers.timers) == 1


@pytest.mark.parametrize("owner", ["lock", "actor"])
@pytest.mark.parametrize("broken", ["stopped", "endpoints"])
def test_a_child_that_cannot_be_installed_is_not_left_behind(tmp_path: Path, actor_host, owner, broken) -> None:
    launched: list[ForwardingSidecarController] = []
    timers = _TimerRecorder()

    def launch(_environ: Any, on_exit: Any) -> ForwardingSidecarController:
        if not timers.timers:
            raise ForwardingSidecarError("start answered", code=OFFLINE)
        launched.append(ForwardingSidecarController(
            (sys.executable, str(FIXTURE)), _up(tmp_path), on_exit=on_exit,
            environ={"FAKE_FORWARD_RECEIPT": str(tmp_path / "receipt.jsonl")},
        ))
        if broken == "stopped":
            supervisor.close()
        return launched[0]

    def endpoints(controller: Any, **options: Any) -> ForwardingEndpoints:
        if broken == "endpoints":
            raise RuntimeError("no endpoints")
        return ForwardingEndpoints(controller, **options)

    supervisor = ForwardingSidecarSupervisor(
        {}, event_log=lambda *_a, **_k: None, controller_factory=launch,
        scheduler=GenerationScheduler(timer_factory=timers), jitter_source=lambda: 0.5,
        slots=_slots, endpoints_factory=endpoints,
        **({"own_io": True, "actor_host": actor_host} if owner == "actor" else {}),
    )
    supervisor.ensure_started()
    try:
        with suppress(TimeoutError, RuntimeError):
            timers.timers[-1].fire()
        assert len(launched) == 1
        assert launched[0]._process.poll() is not None, "the sidecar outlived its launch"
    finally:
        for controller in launched:
            controller.close()
        supervisor.close()


def _ups(tmp_path: Path) -> int:
    lines = (tmp_path / "receipt.jsonl").read_text(encoding="utf-8").splitlines()
    return sum(json.loads(line)["op"] == "up" for line in lines)


def test_daemon_started_offline_connects_when_the_network_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, forwarding_slots
) -> None:
    offline = tmp_path / "offline"
    offline.touch()
    app = _app(tmp_path, monkeypatch, extra_env={"FAKE_FORWARD_OFFLINE": str(offline)})
    events = _watch(app, monkeypatch)
    try:
        app._discover_peer_endpoints()
        assert app._forwarding_status_json()["state"] == "waiting-network"
        monkeypatch.setattr(
            "mobe.core.edge.services.forwarding.relaunch.NETWORK_WAIT_FIRST_SECONDS", 0.05
        )
        deadline = time.monotonic() + 30.0
        while _ups(tmp_path) < 5:
            assert time.monotonic() < deadline, "the daemon stopped trying"
            time.sleep(0.05)
        assert app._forwarding_status_json()["state"] == "waiting-network"
        offline.unlink()
        _drive_reconcile_until(app, "running")
        assert app._forwarding_status_json()["failures"] == 0
        assert [event for event, _fields in events].count(WAITING) == 1
        assert [event for event, _fields in events].count(BACK) == 1
    finally:
        app._close()


def test_sidecar_lost_while_offline_after_sleep_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, forwarding_slots
) -> None:
    offline = tmp_path / "offline"
    app = _app(tmp_path, monkeypatch, extra_env={"FAKE_FORWARD_OFFLINE": str(offline)})
    _watch(app, monkeypatch)
    try:
        assert app._discover_peer_endpoints() == forwarding_slots.running
        offline.touch()
        app._reconcile_forwarding_endpoints()
        assert app._forwarding_status_json()["state"] == "running"

        _terminate_sidecar(app)
        _drive_reconcile_until(app, "waiting-network")
        offline.unlink()
        _drive_reconcile_until(app, "running")
        assert app._discover_peer_endpoints() == forwarding_slots.running
    finally:
        app._close()


def test_status_says_waiting_and_never_asks_for_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, forwarding_slots
) -> None:
    offline = tmp_path / "offline"
    offline.touch()
    app = _app(tmp_path, monkeypatch, extra_env={"FAKE_FORWARD_OFFLINE": str(offline)})
    _watch(app, monkeypatch)
    try:
        app._discover_peer_endpoints()
        status = app._forwarding_status_json()
        assert status["state"] == "waiting-network"
        assert "正在等网络" in status["detail"]
        assert "重启" not in status["detail"] and "restart" not in status["detail"]
        assert status["restartRequired"] is False
        assert app.handle("ping", {})["forwarding"]["network"] == "waiting"
    finally:
        app._close()


def test_status_tells_a_refused_certificate_from_a_missing_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, forwarding_slots
) -> None:
    offline = tmp_path / "offline"
    offline.write_text(UNTRUSTED, encoding="utf-8")
    app = _app(tmp_path, monkeypatch, extra_env={"FAKE_FORWARD_OFFLINE": str(offline)})
    events = _watch(app, monkeypatch)
    monkeypatch.setattr("mobe.core.edge.services.forwarding.relaunch.NETWORK_WAIT_FIRST_SECONDS", 0.05)
    monkeypatch.setattr("mobe.core.edge.services.forwarding.relaunch.NETWORK_WAIT_LONGEST_SECONDS", 0.2)
    try:
        app._discover_peer_endpoints()
        refused = app._forwarding_status_json()
        assert refused["state"] == "waiting-network"
        assert refused["detail"] == (
            "中继清单服务器 relay.example 的证书不通过，会自动重试。可能是上网登录页还没通过，或本机时间不准"
        )
        assert daemon_status(app, {})["network"] == "untrusted"

        replacement = tmp_path / "replacement"
        replacement.touch()
        replacement.replace(offline)
        deadline = time.monotonic() + 30.0
        while daemon_status(app, {})["network"] != "waiting":
            assert time.monotonic() < deadline, "the cause never changed"
            time.sleep(0.05)
        assert app._forwarding_status_json()["detail"] == (
            "连不上中继清单服务器 relay.example，正在等网络，恢复后会自动连接。如果其他网站能打开，请检查中继清单地址"
        )
        offline.unlink()
        _drive_reconcile_until(app, "running")
        assert "network" not in daemon_status(app, {})
        causes = [fields["cause"] for event, fields in events if event == WAITING]
        assert causes == ["untrusted", "waiting"]
        assert {fields["host"] for event, fields in events if event == WAITING} == {"relay.example"}
    finally:
        app._close()
