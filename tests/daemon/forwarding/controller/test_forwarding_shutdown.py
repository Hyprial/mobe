"""Regression coverage for retiring a stalled forwarding owner (KP-160)."""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mobe.core.app.bootstrap.discovery import ForwardingEndpoints
from mobe.core.edge.services.forwarding import (
    ForwardingControllerAuthority,
    ForwardingSidecarController,
    ForwardingSidecarError,
    ForwardingSidecarSupervisor,
)
from mobe.kernel import GenerationScheduler
from tests.daemon.forwarding.sidecar.test_forwarding_sidecar_controller import FIXTURE, _up
from tests.daemon.forwarding.supervisor.test_forwarding_supervisor import (
    _Controller,
    _slots,
    _TimerRecorder,
)


def test_brief_backlog_does_not_count_as_three_failed_health_checks(actor_host, monkeypatch) -> None:
    entered = threading.Event()
    release = threading.Event()
    admitted = threading.Barrier(4, timeout=4)
    calls = []
    events = []
    timers = _TimerRecorder()

    class Busy(_Controller):
        def map_peer(self, peer, address, slot):
            entered.set()
            assert release.wait(6)
            calls.append("map")
            return slot

        def status(self):
            calls.append("poll")
            return super().status()

        def close(self):
            calls.append("close")
            super().close()

    app = ForwardingSidecarSupervisor(
        {}, event_log=lambda level, event, **kw: events.append(event),
        controller_factory=lambda environ, on_exit: Busy(), own_io=True, actor_host=actor_host,
        scheduler=GenerationScheduler(timer_factory=timers), slots=_slots, jitter_source=lambda: 0.5,
        endpoints_factory=ForwardingEndpoints,
    )
    try:
        app.ensure_started()
        backend = app.endpoints()
        owner = backend.controller
        for _ in range(16):
            with pytest.raises(TimeoutError):
                owner.map_peer("peer", "address", "slot", timeout=0.005)
        assert entered.wait(1)
        original = owner._admit

        def record(command, *args, **kwargs):
            try:
                return original(command, *args, **kwargs)
            finally:
                if threading.current_thread().name.startswith("poll-check"):
                    admitted.wait()

        monkeypatch.setattr(owner, "_admit", record)
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="poll-check") as pool:
            polls = [pool.submit(backend.list_reachable_endpoints) for _ in range(3)]
            try:
                admitted.wait()
                with pytest.raises(ForwardingSidecarError, match="overloaded"):
                    owner.map_peer("extra", "address", "slot")
            finally:
                release.set()
            assert all(future.result(timeout=5) == _slots() for future in polls)
        assert "zenoh.forwarding.failed" not in events
        assert not timers.timers and app.state == "running"
        assert backend.last_poll is not None and backend.last_poll["ok"] is True
        assert calls == ["map"] * 16 + ["poll"]
    finally:
        release.set()
        app.close()


def test_poll_respects_intervening_write_and_reserved_close(actor_host, monkeypatch) -> None:
    started = threading.Event()
    release = threading.Event()
    joined = threading.Event()
    closing = threading.Event()
    mappings = {}
    calls = []

    class Busy(_Controller):
        def status(self):
            calls.append("poll")
            started.set()
            assert release.wait(6)
            return tuple(mappings), dict(mappings)

        def map_peer(self, peer, address, slot):
            calls.append("map")
            mappings[peer] = slot
            return slot

        def close(self):
            calls.append("close")
            super().close()

    owner = ForwardingControllerAuthority(Busy(), capacity=2, actor_host=actor_host)
    original = owner._admit
    replies = []

    def record(command, *args, **kwargs):
        reply = original(command, *args, **kwargs)
        if kwargs["closing"]:
            closing.set()
        elif threading.current_thread().name.startswith("poll-check"):
            replies.append(reply)
            if len(replies) == 3:
                joined.set()
        return reply

    monkeypatch.setattr(owner, "_admit", record)
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="poll-check") as pool:
        try:
            before = pool.submit(owner.status)
            assert started.wait(2)
            with pytest.raises(TimeoutError):
                owner.map_peer("peer", "address", "slot", timeout=0.005)
            after = [pool.submit(owner.status) for _ in range(2)]
            assert joined.wait(2)
            close = pool.submit(owner.close)
            assert closing.wait(2)
            with pytest.raises(ForwardingSidecarError):
                owner.status()
        finally:
            release.set()
        assert before.result(timeout=3) == ((), {})
        one, two = [job.result(timeout=3) for job in after]
        assert one == two == (("peer",), {"peer": "slot"})
        one[1].clear()
        assert two[1] == {"peer": "slot"}
        close.result(timeout=3)
    assert calls == ["poll", "map", "poll", "close"]


def test_saturated_owner_retires_before_first_relaunch(actor_host) -> None:
    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []
    timers = _TimerRecorder()

    class Busy(_Controller):
        def map_peer(self, peer: str, address: str, slot: str) -> str:
            entered.set()
            assert release.wait(5)
            calls.append("map")
            return slot

        def interrupt_for_close(self) -> None:
            calls.append("interrupt")
            release.set()

        def close(self) -> None:
            calls.append("close")
            super().close()

    def factory(environ, on_exit):
        calls.append("launch")
        return Busy()

    app = ForwardingSidecarSupervisor(
        {}, event_log=lambda *a, **kw: None,
        controller_factory=factory, own_io=True, actor_host=actor_host,
        scheduler=GenerationScheduler(timer_factory=timers),
        slots=_slots, jitter_source=lambda: 0.5,
    endpoints_factory=ForwardingEndpoints)
    try:
        app.ensure_started()
        backend = app.endpoints()
        owner = backend.controller
        owner._timeout = 0.35
        for _ in range(16):
            with pytest.raises(TimeoutError):
                owner.map_peer("peer", "address", "slot", timeout=0.01)
        assert entered.wait(1)
        with pytest.raises(ForwardingSidecarError):
            owner.map_peer("extra", "address", "slot")
        for _ in range(3):
            backend.list_reachable_endpoints()
        assert len(timers.timers) == 1
        timers.timers[0].fire()
        assert calls == ["launch", "interrupt"] + ["map"] * 16 + ["close", "launch"]
        assert app.state == "running"
    finally:
        release.set()
        app.close()


def test_full_owner_does_not_discard_accepted_work_to_make_room_for_close(actor_host) -> None:
    entered = threading.Event()
    release = threading.Event()
    closed = threading.Event()
    calls: list[str] = []

    class SlowWork(_Controller):
        def status(self):
            entered.set()
            assert release.wait(5)
            calls.append("status")
            return super().status()

        def close(self) -> None:
            calls.append("close")
            super().close()
            closed.set()

    owner = ForwardingControllerAuthority(SlowWork(), capacity=1, timeout=0.25, actor_host=actor_host)
    try:
        with pytest.raises(TimeoutError):
            owner.status()
        assert entered.wait(1)
        with pytest.raises(TimeoutError):
            owner.close()
        assert not closed.is_set()
    finally:
        release.set()
    assert closed.wait(2)
    owner.close()
    assert calls == ["status", "close"]


def test_shutdown_retry_joins_accepted_close_and_refuses_new_work(actor_host) -> None:
    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    class SlowClose(_Controller):
        def close(self) -> None:
            calls.append("close")
            entered.set()
            assert release.wait(5)
            super().close()

        def status(self):
            calls.append("status")
            return super().status()

    owner = ForwardingControllerAuthority(SlowClose(), timeout=0.25, actor_host=actor_host)
    try:
        with pytest.raises(TimeoutError):
            owner.close()
        assert entered.wait(1)
        with pytest.raises(ForwardingSidecarError):
            owner.status()
    finally:
        release.set()
    owner.close()
    owner.close()
    assert calls == ["close"]


def test_shutdown_interrupts_only_the_stuck_child_without_reporting_a_crash(
    actor_host, tmp_path: Path,
) -> None:
    exits: list[int] = []
    entered = threading.Event()

    class Stalled(ForwardingSidecarController):
        def status(self):
            entered.set()
            self._process.wait(timeout=5)
            return (), {}

    controller = Stalled(
        (sys.executable, str(FIXTURE)), _up(tmp_path),
        environ={"FAKE_FORWARD_RECEIPT": str(tmp_path / "receipt.jsonl")},
        on_exit=exits.append,
    )
    owner = ForwardingControllerAuthority(controller, actor_host=actor_host, timeout=0.35)
    child = controller._process
    try:
        with pytest.raises(TimeoutError):
            owner.status()
        assert entered.wait(1)
        assert child.poll() is None
        owner.close()
        controller._monitor_thread.join(2)
        assert not controller._monitor_thread.is_alive()
        assert child.poll() is not None
        assert all(s is None or s.closed for s in (child.stdin, child.stdout, child.stderr))
        assert exits == []
    finally:
        if child.poll() is None:
            child.kill()
        controller.close()
