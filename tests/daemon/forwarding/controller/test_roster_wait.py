"""A slow remote group roster must not hold up unrelated sidecar operations."""

from __future__ import annotations

import queue
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mobe.core.edge.services.forwarding import (
    ForwardingControllerAuthority,
    ForwardingSidecarController,
    ForwardingSidecarError,
)
from mobe.core.edge.services.forwarding import authority
from mobe.core.edge.services.forwarding.membership import wire as membership_wire
from mobe.core.edge.services.forwarding.policy import FORWARD_PROTOCOL_VERSION
from mobe.core.edge.services.forwarding.replies import ReplyDispatcher
from mobe.kernel import AdmissionResult, ipc_errors


class Wire:
    def __init__(self, host, capacity=3, **owner_options):
        self.writes = queue.Queue()
        self.closed = threading.Event()
        self.threads = []
        wire = object.__new__(ForwardingSidecarController)
        wire._lock = threading.Lock()
        wire._write_lock = threading.Lock()
        wire._replies = ReplyDispatcher()
        wire._timeout = 3.0
        wire._closing = False
        wire._process = SimpleNamespace(poll=lambda: 0)
        wire._send = self.send
        wire._terminate_owned_process = self.close
        self.owner = ForwardingControllerAuthority(wire, capacity=capacity, actor_host=host, **owner_options)

    def send(self, request):
        self.threads.append(threading.current_thread())
        self.writes.put(request)
        if request["op"] == "status":
            self.emit(event="state", peers=[])

    def close(self):
        self.closed.set()
        self.owner._controller._replies.fail(
            ForwardingSidecarError("forwarding sidecar closed stdout with status 0", code="FORWARD_PROTOCOL")
        )

    def emit(self, **event):
        self.owner._controller._replies.deliver(
            {"v": FORWARD_PROTOCOL_VERSION, **event}
        )

    def result(self, request, n):
        self.emit(event="membership-result", op=request["op"], requestId=request["requestId"], data={"n": n})

    def roster(self, timeout=4.0):
        return self.owner.membership_request("dm-roster", {"spaceId": "space", "tailnetId": "root"}, timeout=timeout)


class _DelayedStatusWire(Wire):
    def __init__(self, host, capacity=3):
        super().__init__(host, capacity)
        self.status_thread = None

    def send(self, request):
        current = threading.current_thread()
        self.threads.append(current)
        self.writes.put(request)
        if request["op"] == "status":
            self.status_thread = current
            threading.Timer(0.1, lambda: self.emit(event="state", peers=[])).start()


class _DeferredCell:
    def __init__(self) -> None:
        self.commands: list[object] = []

    def tell(self, command: object) -> AdmissionResult:
        self.commands.append(command)
        return AdmissionResult.ACCEPTED


class _DeferredActorHost:
    def __init__(self) -> None:
        self.cell = _DeferredCell()

    def spawn(self, _spec):
        return self.cell


def _deferred_authority():
    controller = object.__new__(ForwardingSidecarController)
    controller._lock = threading.Lock()
    controller._write_lock = threading.Lock()
    controller._replies = ReplyDispatcher()
    controller._timeout = 1.0
    controller._closing = False
    controller._send = lambda _request: None
    owner = ForwardingControllerAuthority(
        controller, capacity=1, timeout=0.01, actor_host=_DeferredActorHost()
    )
    return owner, controller


def test_abandoned_roster_before_actor_dispatch_releases_waiter():
    owner, controller = _deferred_authority()
    result: list[BaseException] = []
    caller = threading.Thread(
        target=lambda: _append_error(
            result, owner.membership_request, "dm-roster", {"spaceId": "space", "tailnetId": "root"}
        )
    )
    caller.start()
    caller.join(2)
    assert not caller.is_alive()
    assert result
    assert owner._pending
    operation_id = next(iter(owner._pending))
    owner._receive(owner._cell.commands[0])
    assert operation_id not in owner._pending
    assert not controller._replies._waiters


def _append_error(result, function, *args):
    try:
        function(*args, timeout=0.01)
    except BaseException as error:
        result.append(error)


def test_roster_release_after_actor_dispatch_is_idempotent():
    owner, controller = _deferred_authority()
    result: list[BaseException] = []
    caller = threading.Thread(
        target=lambda: _append_error(
            result, owner.membership_request, "dm-roster", {"spaceId": "space", "tailnetId": "root"}
        )
    )
    caller.start()
    deadline = time.monotonic() + 2
    while not owner._cell.commands and time.monotonic() < deadline:
        time.sleep(0.001)
    owner._receive(owner._cell.commands[0])
    caller.join(2)
    assert not caller.is_alive()
    assert result
    assert not owner._pending
    assert not controller._replies._waiters


def test_busy_remote_roster_keeps_single_writer_and_distinct_reads(actor_host):
    wire = Wire(actor_host)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(wire.roster)
        request = wire.writes.get(timeout=2)
        try:
            second = pool.submit(wire.roster)
            other = wire.writes.get(timeout=1)
            assert request["op"] == other["op"] == "dm-roster"
            assert request["requestId"] != other["requestId"]
            assert pool.submit(wire.owner.status).result(1) == ((), {})
            assert wire.writes.get(timeout=1)["op"] == "status"
            assert not first.done() and not second.done()
            wire.result(other, 2)
            assert second.result(1) == {"n": 2}
            assert not first.done()
            assert len(set(wire.threads)) == 1
        finally:
            wire.result(request, 1)
            assert first.result(2) == {"n": 1}
            wire.owner.close()


def test_status_with_delayed_reply_does_not_wait_on_condition(actor_host, monkeypatch):
    waits: list[tuple[str, str]] = []
    roster_dispatched = threading.Event()
    roster_wait_started = threading.Event()
    original_wait = threading.Condition.wait
    original_get = queue.Queue.get
    wire = _DelayedStatusWire(actor_host)
    original_start_roster_read = wire.owner._controller.start_roster_read

    def start_roster_read(*args, **kwargs):
        roster_dispatched.set()
        return original_start_roster_read(*args, **kwargs)

    wire.owner._controller.start_roster_read = start_roster_read

    def observe_wait(condition, *args, **kwargs):
        caller = sys._getframe(1)
        current = threading.current_thread()
        if wire.status_thread is not None and current.ident == wire.status_thread.ident:
            path = caller.f_code.co_filename.replace("\\", "/")
            waits.append(("/".join(path.split("/")[-2:]), caller.f_code.co_name))
        return original_wait(condition, *args, **kwargs)

    def observe_get(instance, *args, **kwargs):
        caller = sys._getframe(1)
        is_controller_wait = (
            caller.f_code.co_name == "_next"
            and Path(caller.f_code.co_filename).name == "controller.py"
        )
        if roster_dispatched.is_set() and is_controller_wait:
            roster_wait_started.set()
        return original_get(instance, *args, **kwargs)

    monkeypatch.setattr(threading.Condition, "wait", observe_wait)
    monkeypatch.setattr(queue.Queue, "get", observe_get)
    with ThreadPoolExecutor(max_workers=2) as pool:
        roster = pool.submit(wire.roster)
        request = wire.writes.get(timeout=2)
        assert roster_dispatched.wait(1)
        assert roster_wait_started.wait(1), (
            roster.done(), roster.exception() if roster.done() else None
        )
        status = pool.submit(wire.owner.status)
        assert wire.writes.get(timeout=1)["op"] == "status"
        assert status.result(1) == ((), {})
        assert not roster.done()
        assert any(
            path.endswith("/queue.py") and function == "get" for path, function in waits
        ), waits
        assert not [site for site in waits if site[0] == "forwarding/controller.py"]
        wire.result(request, 1)
        assert roster.result(1) == {"n": 1}


def test_roster_duration_includes_time_after_the_actor_hands_off_the_read(actor_host, monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr(authority, "time", SimpleNamespace(monotonic=lambda: now))
    events = []
    wire = Wire(actor_host, logger=lambda *_, **fields: events.append(fields))
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            roster = pool.submit(wire.roster)
            request = wire.writes.get(timeout=1)
            assert wire.owner.status() == ((), {})
            assert not events
            now += 2.25
            wire.result(request, 1)
            assert roster.result(1) == {"n": 1}
    finally:
        wire.owner.close()

    assert events == [{
        "operation": "dm-roster", "totalDurationMs": 2250.0, "queueDurationMs": 0.0,
        "leg": "dm-roster", "outcome": "success", "suppressed": 0,
    }]


def test_awaited_roster_retains_capacity_and_close_wakes_the_reader(actor_host):
    wire = Wire(actor_host, capacity=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(wire.roster)
        request = wire.writes.get(timeout=2)
        try:
            with pytest.raises(ForwardingSidecarError) as refused:
                wire.roster()
            assert (refused.value.code, str(refused.value), refused.value.cause) == (
                "FORWARD_PROTOCOL", "forwarding sidecar I/O owner overloaded", "queue-full"
            )
            assert pool.submit(wire.owner.status).result(1) == ((), {})
            assert wire.writes.get(timeout=1)["op"] == "status"
            assert not first.done()
            pool.submit(wire.owner.close).result(1)
            assert wire.closed.is_set()
            with pytest.raises(ForwardingSidecarError):
                first.result(1)
            assert not wire.owner._pending
            with pytest.raises(ForwardingSidecarError) as after_close:
                wire.roster()
            assert (after_close.value.code, str(after_close.value), after_close.value.cause) == (
                "FORWARD_PROTOCOL", "forwarding sidecar I/O owner overloaded", "shutdown"
            )
            assert wire.writes.empty()
        finally:
            wire.result(request, 1)
            wire.owner.close()


def test_roster_deadline_late_answer_and_wrong_operation_are_isolated(actor_host):
    wire = Wire(actor_host, capacity=1)
    try:
        with pytest.raises(ForwardingSidecarError) as caught:
            wire.roster(timeout=0.08)
        assert caught.value.code == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT
        old = wire.writes.get(timeout=1)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(wire.roster)
            current = wire.writes.get(timeout=1)
            wire.result(old, 1)
            wire.result({**current, "op": "membership-status"}, 2)
            with pytest.raises(ForwardingSidecarError, match="operation mismatch"):
                future.result(1)
            again = pool.submit(wire.roster)
            wire.result(wire.writes.get(timeout=1), 3)
            assert again.result(1) == {"n": 3}
        assert not wire.owner._pending
    finally:
        wire.owner.close()


@pytest.mark.parametrize(("remaining", "allowed"), [(2.0, 2.0), (12.0, 4.0)])
def test_roster_reader_caps_wait_at_both_deadlines(actor_host, monkeypatch, remaining, allowed):
    wire = Wire(actor_host)
    controller = wire.owner._controller
    now = time.monotonic()
    monkeypatch.setattr(membership_wire, "time", SimpleNamespace(monotonic=lambda: now))
    reader = Mock(wraps=controller._next)
    monkeypatch.setattr(controller, "_next", reader)
    try:
        read = controller.start_roster_read({"spaceId": "space", "tailnetId": "root"}, deadline=now + 4)
        wire.result(wire.writes.get(timeout=1), 1)
        assert read.wait(remaining) == {"n": 1}
        assert reader.call_args.kwargs["deadline"] == now + allowed
    finally:
        wire.owner.close()


def test_roster_with_expired_handoff_does_not_read_after_deadline(actor_host, monkeypatch):
    wire = Wire(actor_host, capacity=1)
    now = time.monotonic()
    monkeypatch.setattr(authority, "time", SimpleNamespace(monotonic=lambda: now))
    reader = Mock(wraps=wire.owner._controller._next)

    def delayed_send(request):
        nonlocal now
        wire.send(request)
        now += 5
        wire.result(request, 1)

    monkeypatch.setattr(wire.owner._controller, "_send", delayed_send)
    monkeypatch.setattr(wire.owner._controller, "_next", reader)
    try:
        with pytest.raises(ForwardingSidecarError) as caught:
            wire.roster()
        assert caught.value.code == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT
        assert wire.writes.get(timeout=1)["op"] == "dm-roster"
        reader.assert_not_called()
        assert not wire.owner._pending
    finally:
        wire.owner.close()


def test_dispatched_roster_cannot_succeed_after_its_original_deadline(actor_host, monkeypatch):
    wire = Wire(actor_host, capacity=1)
    now = time.monotonic()
    monkeypatch.setattr(authority, "time", SimpleNamespace(monotonic=lambda: now))
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            read = pool.submit(wire.roster)
            request = wire.writes.get(timeout=1)
            now += 5
            wire.result(request, 1)
            with pytest.raises(ForwardingSidecarError) as caught:
                read.result(1)
            assert caught.value.code == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT
        assert not wire.owner._pending
    finally:
        wire.owner.close()


def test_queued_roster_does_not_overtake_membership_writes(actor_host):
    wire = Wire(actor_host)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            write = pool.submit(wire.owner.membership_request, "invite-create", {"tailnetId": "root"}, timeout=2)
            request = wire.writes.get(timeout=1)
            read = pool.submit(wire.roster, 0.05)
            with pytest.raises(queue.Empty):
                wire.writes.get(timeout=0.15)
            wire.result(request, 1)
            assert write.result(1) == {"n": 1}
            with pytest.raises(ForwardingSidecarError) as caught:
                read.result(1)
            assert caught.value.code == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT
            assert wire.writes.empty()
            assert not wire.owner._pending
        finally:
            wire.owner.close()
