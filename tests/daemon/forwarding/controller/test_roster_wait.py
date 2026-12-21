"""A slow remote group roster must not hold up unrelated sidecar operations."""

from __future__ import annotations

import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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
from mobe.kernel import ipc_errors


class Wire:
    def __init__(self, host, capacity=3):
        self.writes = queue.Queue()
        self.events = queue.Queue()
        self.closed = threading.Event()
        self.threads = []
        wire = object.__new__(ForwardingSidecarController)
        wire._lock = threading.Lock()
        wire._write_lock = threading.Lock()
        wire._events = self.events
        wire._timeout = 3.0
        wire._closing = False
        wire._process = SimpleNamespace(poll=lambda: 0)
        wire._send = self.send
        wire._terminate_owned_process = self.close
        wire._ensure_response_state()
        self.owner = ForwardingControllerAuthority(wire, capacity=capacity, actor_host=host)

    def send(self, request):
        self.threads.append(threading.current_thread())
        self.writes.put(request)
        if request["op"] == "status":
            self.emit(event="state", peers=[])

    def close(self):
        self.closed.set()
        self.events.put(None)

    def emit(self, **event):
        self.events.put(json.dumps({"v": FORWARD_PROTOCOL_VERSION, **event}).encode())

    def result(self, request, n):
        self.emit(event="membership-result", op=request["op"], requestId=request["requestId"], data={"n": n})

    def roster(self, timeout=4.0):
        return self.owner.membership_request("dm-roster", {"spaceId": "space", "tailnetId": "root"}, timeout=timeout)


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


def test_awaited_roster_retains_capacity_and_close_wakes_the_reader(actor_host):
    wire = Wire(actor_host, capacity=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(wire.roster)
        request = wire.writes.get(timeout=2)
        try:
            with pytest.raises(ForwardingSidecarError, match="overloaded"):
                wire.roster()
            assert pool.submit(wire.owner.status).result(1) == ((), {})
            assert wire.writes.get(timeout=1)["op"] == "status"
            assert not first.done()
            pool.submit(wire.owner.close).result(1)
            assert wire.closed.is_set()
            with pytest.raises(ForwardingSidecarError):
                first.result(1)
            assert not wire.owner._pending
            with pytest.raises(ForwardingSidecarError):
                wire.roster()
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
    reader = Mock(wraps=controller._await_response)
    monkeypatch.setattr(controller, "_await_response", reader)
    try:
        read = controller.start_roster_read({"spaceId": "space", "tailnetId": "root"}, deadline=now + 4)
        wire.result(wire.writes.get(timeout=1), 1)
        assert read(remaining) == {"n": 1}
        assert reader.call_args.kwargs["deadline"] == now + allowed
    finally:
        wire.owner.close()


def test_roster_with_expired_handoff_does_not_enter_response_reader(actor_host, monkeypatch):
    wire = Wire(actor_host, capacity=1)
    now = time.monotonic()
    monkeypatch.setattr(authority, "time", SimpleNamespace(monotonic=lambda: now))
    reader = Mock(wraps=wire.owner._controller._await_response)

    def delayed_send(request):
        nonlocal now
        wire.send(request)
        now += 5
        wire.result(request, 1)

    monkeypatch.setattr(wire.owner._controller, "_send", delayed_send)
    monkeypatch.setattr(wire.owner._controller, "_await_response", reader)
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
