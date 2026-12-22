"""The host's own subscription replaces the per-request probe and the watcher ping (#1545).

Design: gui-polls-and-write-locks-2026-12-20 §A.5.  The daemon is the rebind
suite's ``PhaseDaemon`` behind a real ``GuiRuntimeHost``; the host's internal
stream is a scripted frame source installed as ``watch.open_frames``, so a test
decides when the stream opens, beats, reports a catalog change or ends.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import queue
import threading
import time

import pytest

from mobe.gui.request.request_http.bootstrap import gui
from mobe.gui.request.request_http.errors import HttpFailure
from mobe.gui.request.request_http.server import RequestHttpServer
from mobe.gui.request.request_http.streams import watch
from mobe.kernel import canonical_user_uri, ipc_errors
from mobe.kernel.impl.ipc import gui_host
from tests.shell.request_http.rebind.support import (
    OTHER, OWNER, gui_config, install_daemon, list_result, new_host, write_home,
)


CONTRACT_MOCK = Path(__file__).resolve().parents[4] / "gui" / "src" / "dev" / "contract-mock" / "contract.generated.json"


class Frames:
    """One scripted internal stream; it keeps delivering what was queued even after close."""

    def __init__(self, params):
        self.params = params
        self.queue: queue.Queue = queue.Queue()
        self.closed = threading.Event()

    def read(self, timeout):
        try:
            item = self.queue.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None
        if item is None:
            raise EOFError
        return item

    def close(self):
        self.closed.set()


class Opener:
    def __init__(self):
        self.streams: list[Frames] = []
        self.attempts = 0
        self.refuse = False

    def __call__(self, socket_path, params, timeout):
        self.attempts += 1
        if self.refuse:
            raise OSError("no internal slot")
        stream = Frames(params)
        self.streams.append(stream)
        return stream


def settle(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    return predicate()


def frame(daemon, seq, kind="reset", **extra):
    fields = {"reason": "open"} if seq == 1 and kind == "reset" else {}
    return {"result": {"type": kind, "seq": seq, "epoch": daemon.epoch, "phase": daemon.phase, **fields, **extra}}


@pytest.fixture
def entry(tmp_path, monkeypatch):
    write_home(tmp_path, owner=OWNER)
    daemon = install_daemon(monkeypatch, tmp_path, owner=OWNER, phase="serving")
    daemon.handlers["conversations.list"] = list_result
    readiness = {"onboarding": True, "inbox-service": True, "lark-service": True}
    monkeypatch.setattr(daemon, "readiness", readiness, raising=False)
    ping = daemon._ping
    monkeypatch.setattr(daemon, "_ping", lambda: {**ping(), "catalogReadiness": dict(readiness)})
    opener = Opener()
    monkeypatch.setattr(watch, "open_frames", opener)
    host = new_host(tmp_path)
    server = RequestHttpServer(gui_config(tmp_path, owner=OWNER), request_once=host, listen=False)
    server.start()
    try:
        yield daemon, server, opener, host
    finally:
        server.shutdown()
        host.close()


def invoke(server):
    return server._invoke("conversations.list", "test", time.monotonic(), {}, None)


def probes(daemon):
    return sum(method in {"ping", "onboarding.status"} for method, _ in daemon.calls)


def healthy(server, opener, daemon):
    settle(lambda: opener.streams)
    if opener.streams:
        opener.streams[-1].queue.put(frame(daemon, 1))
    settle(lambda: server.principal_watch() == "healthy")
    assert invoke(server).status == 200
    daemon.calls.clear()


def test_hundred_idle_requests_send_no_probe_ipc(entry):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    for _ in range(100):
        assert invoke(server).status == 200
    assert probes(daemon) == 0
    assert sum(method == "conversations.list" for method, _ in daemon.calls) == 100
    assert opener.streams[-1].params == {"from": canonical_user_uri(OWNER)}


def test_stream_end_makes_the_next_request_probe(entry):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    opener.refuse = True
    opener.streams[-1].queue.put(None)
    assert settle(lambda: server.principal_watch() != "healthy")
    assert invoke(server).status == 200
    assert any(method == "ping" for method, _ in daemon.calls)


def test_readiness_flip_in_one_epoch_refetches_the_view(entry):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    daemon.readiness["inbox-service"] = False
    daemon.overrides["conversations.list"] = {"state": "not-ready", "callable": False, "reason": "SERVICE_NOT_READY"}
    opener.refuse = True
    opener.streams[-1].queue.put(frame(daemon, 2, "catalog"))
    assert settle(lambda: server.principal_watch() != "healthy")
    assert invoke(server).payload["code"] == "HTTP_NOT_READY"
    assert any(method == "daemon.catalog" for method, _ in daemon.calls)
    assert not daemon.dispatched("conversations.list")


def test_restart_before_dispatch_is_retried_once_after_a_forced_refresh(entry):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    answers = []

    def restarted(params):
        answers.append(daemon.epoch)
        if len(answers) == 1:
            daemon.epoch = "restarted"
            raise ipc_errors.DaemonUnavailableError("daemon restarted", before_send=True)
        return list_result(params)

    daemon.handlers["conversations.list"] = restarted
    result = invoke(server)
    assert result.status == 200, result.payload
    assert answers == ["daemon-epoch-1", "restarted"]
    assert server.current_view().backend.epoch == "restarted"


@pytest.mark.parametrize("error", [
    ipc_errors.DaemonDisconnectedError("lost"),
    ipc_errors.DaemonUnavailableError("answered by the daemon"),
    ipc_errors.IpcTimeoutError("late", before_send=False),
])
def test_unknown_outcome_is_never_retried(entry, error):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    calls = []

    def lost(params):
        calls.append(params)
        raise error

    daemon.handlers["conversations.list"] = lost
    invoke(server)
    assert len(calls) == 1


def test_a_refused_dispatch_is_retried_at_most_once(entry):
    daemon, server, opener, _host = entry
    opener.refuse = True
    calls = []

    def refused(params):
        calls.append(params)
        raise ipc_errors.DaemonRestoringError("restoring")

    daemon.handlers["conversations.list"] = refused
    daemon.calls.clear()
    assert invoke(server).payload["code"] == "DAEMON_RESTORING"
    assert len(calls) == 2
    assert sum(method == "daemon.catalog" for method, _ in daemon.calls) == 1


def test_stale_events_from_an_old_binding_are_discarded(entry, tmp_path):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    old = opener.streams[-1]
    replacement = new_host(tmp_path)
    try:
        server.rebind(server.config, request_once=replacement)
        assert old.closed.is_set()
        assert settle(lambda: len(opener.streams) == 2)
        healthy(server, opener, daemon)
        old.queue.put(frame(daemon, 2, "catalog", epoch="other"))
        assert settle(lambda: old.queue.empty())
        time.sleep(0.1)
        assert server.principal_watch() == "healthy"
        assert invoke(server).status == 200
        assert probes(daemon) == 0
    finally:
        server.shutdown()
        replacement.close()


def test_open_failures_fall_back_to_probing_and_back_off(entry):
    daemon, server, opener, _host = entry
    opener.refuse = True
    assert settle(lambda: opener.attempts)
    for stream in opener.streams:
        stream.queue.put(None)
    assert invoke(server).status == 200
    daemon.calls.clear()
    assert invoke(server).status == 200
    assert any(method == "ping" for method, _ in daemon.calls)
    attempts = opener.attempts
    time.sleep(3.5)
    assert 1 <= opener.attempts - attempts <= 2
    assert server.principal_watch() is None


def test_watcher_skips_pings_while_healthy_and_checks_at_once_on_end(entry, monkeypatch):
    daemon, server, opener, host = entry
    healthy(server, opener, daemon)
    reopened = threading.Event()

    def reopen(config, stop):
        reopened.set()
        return None

    monkeypatch.setattr(gui, "reopen", reopen)
    stop = threading.Event()
    watcher = threading.Thread(target=gui.watch_principal, args=(server, server.config, gui.LiveHost(host), stop))
    watcher.start()
    try:
        daemon.owner = OTHER
        time.sleep(1.5)
        assert not any(method == "ping" for method, _ in daemon.calls)
        assert not reopened.is_set()
        opener.refuse = True
        opener.streams[-1].queue.put(None)
        assert reopened.wait(2)
    finally:
        stop.set()
        watcher.join(5)
    assert not watcher.is_alive()


def test_immediate_watch_bypasses_the_half_second_throttle(entry):
    daemon, _server, _opener, host = entry
    daemon.calls.clear()
    host._watched_at = 0.0
    assert host.daemon_changed() is False
    assert host.daemon_changed() is False
    assert host.daemon_changed(immediate=True) is False
    assert sum(method == "ping" for method, _ in daemon.calls) == 2


def test_health_lapses_without_a_frame_for_the_health_window(entry, monkeypatch):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    monkeypatch.setattr(watch, "HEALTH_SECONDS", 0.2)
    time.sleep(0.3)
    assert server.principal_watch() is None
    assert invoke(server).status == 200
    assert any(method == "ping" for method, _ in daemon.calls)
    daemon.calls.clear()
    opener.streams[-1].queue.put({"heartbeat": True})
    assert settle(lambda: server.principal_watch() == "healthy")
    assert invoke(server).status == 200
    assert probes(daemon) == 0


def _mock_example(method):
    document = json.loads(CONTRACT_MOCK.read_text(encoding="utf-8"))
    return next(item for item in document["methods"][method]["examples"] if item["kind"] == "success")


def calls_of(daemon, method):
    return sum(name == method for name, _ in daemon.calls)


@pytest.mark.parametrize(("method", "owner_checks"), [
    ("agent.list", 100), ("notifications.status", 100), ("org.list", 100), ("feed.blocks.status", 0),
])
def test_hundred_idle_gui_polls_send_no_ping_and_check_the_owner_only_without_a_selector(entry, method, owner_checks):
    daemon, server, opener, _host = entry
    example = _mock_example(method)
    daemon.handlers[method] = lambda _params: example["result"]
    healthy(server, opener, daemon)
    for _ in range(100):
        result = server._invoke(method, "test", time.monotonic(), dict(example["params"]), None)
        assert result.status == 200, result.payload
    assert calls_of(daemon, "ping") == 0
    assert calls_of(daemon, "onboarding.status") == owner_checks
    assert calls_of(daemon, method) == 100


def test_human_direct_sends_and_directory_reads_skip_the_ping_but_check_the_owner(entry):
    daemon, server, opener, host = entry
    peer = "user:u.ou_" + "a" * 32
    row = {"targetKind": "user", "targetUri": peer, "actor": peer, "status": "unknown",
           "deliverable": True, "orgs": ["group-shared"]}
    daemon.handlers["targets"] = lambda _params: {"targets": [row]}
    daemon.handlers["message.send"] = lambda params: {
        "ok": True, "actingPrincipal": params["actor"], "operationId": params["idempotencyKey"],
        "conversationId": "dc.default", "messageId": "m1",
        "deliveries": [{"target": peer, "messageId": "m1", "accepted": True, "queued": True}],
    }
    healthy(server, opener, daemon)
    for index in range(20):
        body = {"message": "hello", "summary": "hello", "idempotencyKey": f"{index:043d}", "to": [peer]}
        result = server._invoke("message.send", "test", time.monotonic(), body, None)
        assert result.status == 200, result.payload
        assert server._invoke("targets", "test", time.monotonic(), {"kind": "user"}, None).status == 200
    assert calls_of(daemon, "ping") == 0
    assert calls_of(daemon, "onboarding.status") == 80
    assert calls_of(daemon, "targets") == 40
    opener.refuse = True
    opener.streams[-1].queue.put(None)
    assert settle(lambda: server.principal_watch() != "healthy")
    assert host.stream_proof() is None
    daemon.calls.clear()
    assert server._invoke("targets", "test", time.monotonic(), {"kind": "user"}, None).status == 200
    assert sum(name == "onboarding.status" for name, _ in daemon.calls) >= 2


def test_owner_change_before_the_end_reaches_the_host_refuses_unbound_reads(entry):
    daemon, server, opener, _host = entry
    peer = "user:u.ou_" + "a" * 32
    row = {"targetKind": "user", "targetUri": peer, "actor": peer, "status": "unknown",
           "deliverable": True, "orgs": ["group-shared"]}
    daemon.handlers["targets"] = lambda _params: {"targets": [row]}
    example = _mock_example("agent.list")
    daemon.handlers["agent.list"] = lambda _params: example["result"]
    healthy(server, opener, daemon)
    daemon.owner = OTHER
    assert server.principal_watch() == "healthy"
    directory = server._invoke("targets", "test", time.monotonic(), {"kind": "user"}, None)
    assert directory.status != 200 and "result" not in directory.payload
    agents = server._invoke("agent.list", "test", time.monotonic(), {}, None)
    assert agents.status != 200 and agents.dispatch == "not-dispatched"
    body = {"message": "hello", "summary": "hello", "idempotencyKey": "0" * 43, "to": [peer]}
    send = server._invoke("message.send", "test", time.monotonic(), body, None)
    assert send.status != 200
    assert not daemon.dispatched("targets")
    assert not daemon.dispatched("agent.list")
    assert not daemon.dispatched("message.send")


def test_a_stream_reopened_on_a_returned_daemon_does_not_hide_its_new_epoch(tmp_path, monkeypatch):
    write_home(tmp_path)
    daemon = install_daemon(monkeypatch, tmp_path)
    opener = Opener()
    monkeypatch.setattr(watch, "open_frames", opener)
    host = new_host(tmp_path)
    server = RequestHttpServer(gui_config(tmp_path), request_once=host, listen=False)
    server.start()
    reopened = threading.Event()

    def reopen(config, stop):
        reopened.set()
        return None

    monkeypatch.setattr(gui, "reopen", reopen)
    stop = threading.Event()
    watcher = threading.Thread(target=gui.watch_principal, args=(server, server.config, gui.LiveHost(host), stop))
    try:
        assert settle(lambda: opener.streams)
        opener.streams[-1].queue.put(frame(daemon, 1))
        assert settle(lambda: server.principal_watch() == "healthy")
        watcher.start()
        daemon.up = False
        opener.streams[-1].queue.put(None)
        assert settle(lambda: len(opener.streams) == 2)
        daemon.become_bootstrap()
        opener.streams[-1].queue.put(frame(daemon, 1))
        assert settle(lambda: opener.streams[-1].queue.empty())
        time.sleep(0.2)
        daemon.up = True
        assert reopened.wait(3.0), "the watcher trusted a stream opened on another daemon epoch"
    finally:
        stop.set()
        watcher.join(5) if watcher.is_alive() else None
        server.shutdown()
        host.close()


def _watching(server, host, monkeypatch):
    from mobe.kernel.impl.ipc import gui_host

    monkeypatch.setattr(gui_host, "DAEMON_WATCH_SECONDS", 60.0)
    reopened = threading.Event()
    monkeypatch.setattr(gui, "reopen", lambda config, stop: reopened.set())
    stop = threading.Event()
    watcher = threading.Thread(target=gui.watch_principal, args=(server, server.config, gui.LiveHost(host), stop))
    return reopened, stop, watcher


def _returns(server, daemon, opener, move):
    daemon.up = False
    opener.streams[-1].queue.put(None)
    assert settle(lambda: len(opener.streams) == 2)
    assert settle(lambda: not server._host_stream.ended.is_set())
    move()
    daemon.up = True
    opener.streams[-1].queue.put(frame(daemon, 1))


@pytest.mark.parametrize("move", ["bootstrap", "other-owner"])
def test_a_serving_host_follows_a_returned_daemon_of_another_principal(entry, monkeypatch, move):
    daemon, server, opener, host = entry
    healthy(server, opener, daemon)
    reopened, stop, watcher = _watching(server, host, monkeypatch)
    watcher.start()
    try:
        change = daemon.become_bootstrap if move == "bootstrap" else (lambda: daemon.become_serving(OTHER, "daemon-epoch-9"))
        _returns(server, daemon, opener, change)
        assert reopened.wait(3.0), "the watcher trusted a stream opened under another principal"
    finally:
        stop.set()
        watcher.join(5)


def test_a_serving_host_keeps_its_binding_when_its_owner_returns_with_a_new_epoch(entry, monkeypatch):
    daemon, server, opener, host = entry
    healthy(server, opener, daemon)
    reopened, stop, watcher = _watching(server, host, monkeypatch)
    watcher.start()
    try:
        _returns(server, daemon, opener, lambda: daemon.become_serving(OWNER, "daemon-epoch-5"))
        assert settle(lambda: server._host_stream._state == ("daemon-epoch-5", "serving"))
        assert settle(lambda: not server._host_stream.ended.is_set())
        assert server.principal_watch() is None
        assert invoke(server).status == 200
        assert settle(lambda: server.principal_watch() == "healthy")
        assert not reopened.is_set()
    finally:
        stop.set()
        watcher.join(5)


def _user_targets(server):
    return server._invoke("targets", "test", time.monotonic(), {"kind": "user"}, None)


def _target_events(capsys):
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    return [line for line in lines if line["event"].startswith("targets_")]


def _first_read(daemon, happening):
    """Serve ``targets``; ``happening`` runs while the daemon answers the first read."""

    def answer(_params):
        if calls_of(daemon, "targets") == 1:
            happening()
        return {"targets": []}

    daemon.calls.clear()
    daemon.handlers["targets"] = answer


@pytest.mark.parametrize("lapse", ["catalog", "end"])
def test_a_proof_that_lapses_during_target_discovery_is_replaced_by_the_probe_once(entry, capsys, lapse):
    daemon, server, opener, host = entry
    healthy(server, opener, daemon)
    assert host.stream_proof() is not None
    capsys.readouterr()

    def happening():
        opener.refuse = True
        opener.streams[-1].queue.put(frame(daemon, 2, "catalog") if lapse == "catalog" else None)
        assert settle(lambda: host.stream_proof() is None)

    _first_read(daemon, happening)
    answer = _user_targets(server)
    assert answer.status == 200, answer.payload
    assert calls_of(daemon, "targets") == 2
    assert _target_events(capsys) == [{"event": "targets_retried", "reason": "proof-lapsed"}]


@pytest.mark.parametrize(("change", "reason"), [("owner", "owner-changed"), ("revision", "identity-changed")])
def test_a_real_change_during_target_discovery_is_still_refused(entry, capsys, change, reason):
    daemon, server, opener, host = entry
    healthy(server, opener, daemon)
    capsys.readouterr()

    def happening():
        if change == "owner":
            daemon.owner = OTHER
        else:
            host._identity_revision += 1

    _first_read(daemon, happening)
    with pytest.raises(ipc_errors.DaemonUnavailableError):
        host("targets", {"kind": "user"}, socket_path=host.socket_path, timeout=5)
    assert calls_of(daemon, "targets") == 1
    assert _target_events(capsys) == [{"event": "targets_refused", "reason": reason}]


@pytest.mark.parametrize(("method", "reason"), [("ping", "ping-timeout"), ("onboarding.status", "owner-check-timeout")])
def test_a_timed_out_check_refuses_with_its_code_and_is_not_retried(entry, capsys, monkeypatch, method, reason):
    daemon, server, opener, host = entry
    healthy(server, opener, daemon)
    monkeypatch.setattr(host, "stream_proof", lambda: None)
    capsys.readouterr()
    real = gui_host.daemon_request_once

    def slow(name, *args, **kwargs):
        if name == method:
            raise ipc_errors.IpcTimeoutError("private detail")
        return real(name, *args, **kwargs)

    _first_read(daemon, lambda: monkeypatch.setattr(gui_host, "daemon_request_once", slow))
    with pytest.raises(ipc_errors.DaemonUnavailableError):
        host("targets", {"kind": "user"}, socket_path=host.socket_path, timeout=5)
    assert calls_of(daemon, "targets") == 1
    assert _target_events(capsys) == [{"event": "targets_refused", "reason": reason}]


HANG_SECONDS = 30


class CountingRefreshLock:
    def __init__(self, lock, attempts):
        self._lock = lock
        self._attempts_required = attempts
        self._attempts = 0
        self._count_lock = threading.Lock()
        self.ready = threading.Event()

    def __enter__(self):
        with self._count_lock:
            self._attempts += 1
            if self._attempts == self._attempts_required:
                self.ready.set()
        self._lock.acquire()
        return self

    def __exit__(self, *args):
        self._lock.release()


def run_probe_requests(server, lock, first_probe, release_probe, count, after_first_probe=None):
    """Hold the first request in its probe, let the others arrive and wait, then release it."""
    with ThreadPoolExecutor(max_workers=count) as executor:
        try:
            futures = [executor.submit(invoke, server)]
            assert first_probe.wait(HANG_SECONDS)
            if after_first_probe is not None:
                after_first_probe()
            futures += [executor.submit(invoke, server) for _ in range(count - 1)]
            assert lock.ready.wait(HANG_SECONDS)
        finally:
            release_probe.set()
        return [future.result() for future in futures]


def test_simultaneous_requests_share_a_probe(entry, monkeypatch):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    monkeypatch.setattr(server._host_stream, "proves", lambda view: False)
    daemon.calls.clear()

    real_ping = daemon._ping
    first_probe = threading.Event()
    release_probe = threading.Event()
    ping_count = 0
    ping_lock = threading.Lock()

    def slow_ping():
        nonlocal ping_count
        with ping_lock:
            ping_count += 1
            first = ping_count == 1
        if first:
            first_probe.set()
            assert release_probe.wait(HANG_SECONDS)
        return real_ping()

    monkeypatch.setattr(daemon, "_ping", slow_ping)
    lock = CountingRefreshLock(server._refresh_lock, 8)
    monkeypatch.setattr(server, "_refresh_lock", lock)
    results = run_probe_requests(server, lock, first_probe, release_probe, 8)

    assert all(result.status == 200 for result in results)
    assert calls_of(daemon, "ping") == 2
    assert calls_of(daemon, "conversations.list") == 8


def test_request_after_probe_start_cannot_reuse_the_older_epoch(entry, monkeypatch):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    monkeypatch.setattr(server._host_stream, "proves", lambda view: False)
    daemon.calls.clear()

    real_ping = daemon._ping
    first_probe = threading.Event()
    release_probe = threading.Event()

    def slow_ping():
        response = real_ping()
        first_probe.set()
        assert release_probe.wait(HANG_SECONDS)
        return response

    monkeypatch.setattr(daemon, "_ping", slow_ping)
    lock = CountingRefreshLock(server._refresh_lock, 2)
    monkeypatch.setattr(server, "_refresh_lock", lock)

    def restart():
        daemon.epoch = "daemon-epoch-new"

    results = run_probe_requests(server, lock, first_probe, release_probe, 2, restart)

    assert all(result.status == 200 for result in results)
    assert results[1].backend.epoch == "daemon-epoch-new"
    assert server.current_view().backend.epoch == "daemon-epoch-new"


def test_a_reopened_stream_requires_a_new_probe(entry, monkeypatch):
    daemon, server, _opener, _host = entry
    stream = server._host_stream
    binding = server._binding
    assert stream._submit(stream._generation, frame(daemon, 1))
    previous_session = stream.session()
    assert not stream._submit(stream._generation, None)
    view, phase = server.refresh(force=True, binding=binding)
    assert stream.session() == -1
    daemon.calls.clear()

    waiting = threading.Event()
    reopened = threading.Event()
    waiter_thread = None

    class DelayedWaiterLock(CountingRefreshLock):
        def __enter__(self):
            if threading.current_thread() is waiter_thread:
                waiting.set()
                assert reopened.wait(HANG_SECONDS)
            return super().__enter__()

    def wait_for_refresh():
        nonlocal waiter_thread
        waiter_thread = threading.current_thread()
        return server.refresh(force=False, binding=binding)

    monkeypatch.setattr(server, "_refresh_lock", DelayedWaiterLock(server._refresh_lock, 2))
    with ThreadPoolExecutor(max_workers=1) as executor:
        waiter = executor.submit(wait_for_refresh)
        try:
            assert waiting.wait(HANG_SECONDS)
            assert server.refresh(force=False, binding=binding) == (view, phase)
            assert calls_of(daemon, "ping") == 1
            assert stream._submit(stream._generation, frame(daemon, 1))
            assert stream.session() == previous_session + 1
            assert server._binding is binding
            assert server.current_view() is view
            assert not server._needs_rehandshake
            assert not stream.proves(view)
        finally:
            reopened.set()
        assert waiter.result(timeout=HANG_SECONDS) == (view, phase)

    assert calls_of(daemon, "ping") == 2
    assert stream.proves(view)


def test_failed_probe_is_not_shared_with_a_waiter(entry, monkeypatch):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    monkeypatch.setattr(server._host_stream, "proves", lambda view: False)
    daemon.calls.clear()

    real_ping = daemon._ping
    first_probe = threading.Event()
    release_probe = threading.Event()
    ping_count = 0

    def second_ping_fails():
        nonlocal ping_count
        ping_count += 1
        if ping_count == 1:
            first_probe.set()
            assert release_probe.wait(HANG_SECONDS)
        if ping_count == 2:
            raise ipc_errors.DaemonUnavailableError("probe failed")
        return real_ping()

    monkeypatch.setattr(daemon, "_ping", second_ping_fails)
    lock = CountingRefreshLock(server._refresh_lock, 3)
    monkeypatch.setattr(server, "_refresh_lock", lock)
    results = run_probe_requests(server, lock, first_probe, release_probe, 3)

    assert results[0].status == 200
    assert sorted(result.status for result in results[1:]) == [200, 503]
    assert calls_of(daemon, "ping") == 3


def test_a_shared_probe_does_not_replace_the_owner_check(entry, monkeypatch):
    daemon, server, opener, _host = entry
    example = _mock_example("agent.list")
    daemon.handlers["agent.list"] = lambda _params: example["result"]
    healthy(server, opener, daemon)
    monkeypatch.setattr(server._host_stream, "proves", lambda view: False)
    daemon.calls.clear()

    def list_agents():
        return server._invoke("agent.list", "test", time.monotonic(), dict(example["params"]), None)

    real_prove = server._host_stream.prove
    proved = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]
    probes = iter(range(2))

    def hold_after_the_owner_was_read(session, view):
        real_prove(session, view)
        current = next(probes)
        proved[current].set()
        assert release[current].wait(HANG_SECONDS)

    monkeypatch.setattr(server._host_stream, "prove", hold_after_the_owner_was_read)
    lock = CountingRefreshLock(server._refresh_lock, 3)
    monkeypatch.setattr(server, "_refresh_lock", lock)
    with ThreadPoolExecutor(max_workers=3) as executor:
        try:
            futures = [executor.submit(list_agents)]
            assert proved[0].wait(HANG_SECONDS)
            futures += [executor.submit(list_agents) for _ in range(2)]
            assert lock.ready.wait(HANG_SECONDS)
            release[0].set()
            assert proved[1].wait(HANG_SECONDS)
            assert futures[0].result(timeout=HANG_SECONDS).status == 200
            daemon.become_serving(OTHER)
        finally:
            for event in release:
                event.set()
        waiters = [future.result(timeout=HANG_SECONDS) for future in futures[1:]]

    refused = [result for result in waiters if result.status == 503]
    assert len(refused) == 1
    assert (refused[0].code, refused[0].dispatch) == (ipc_errors.DAEMON_UNAVAILABLE, "not-dispatched")
    assert calls_of(daemon, "ping") == 2
    assert calls_of(daemon, "agent.list") == 2


def test_a_replaced_binding_cannot_use_a_shared_probe(entry, tmp_path, monkeypatch):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    monkeypatch.setattr(server._host_stream, "proves", lambda view: False)
    old_binding = server._binding
    old_view = server.current_view()
    server.refresh(force=False, binding=old_binding)
    replacement = new_host(tmp_path)
    try:
        server.rebind(server.config, request_once=replacement)
        stream = server._host_stream
        assert stream.probes.serves(0, server._binding, old_view, stream.session()) is None
        with pytest.raises(HttpFailure) as failure:
            server.refresh(force=False, binding=old_binding)
        assert failure.value.code == ipc_errors.DAEMON_UNAVAILABLE
        assert not daemon.dispatched("conversations.list")
    finally:
        server.shutdown()
        replacement.close()


def test_a_later_request_starts_its_own_probe(entry, monkeypatch):
    daemon, server, opener, _host = entry
    healthy(server, opener, daemon)
    monkeypatch.setattr(server._host_stream, "proves", lambda view: False)
    daemon.calls.clear()

    assert invoke(server).status == 200
    daemon.calls.clear()
    assert invoke(server).status == 200
    assert calls_of(daemon, "ping") == 1
