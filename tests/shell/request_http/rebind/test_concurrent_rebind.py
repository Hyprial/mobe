"""Z-6c review F3: the swap is one step, and a racing request never crosses it.

Through the real HTTP transport (``_require_bearer`` included): a request that is
authenticated with the old bearer and waits on the refresh lock while ``rebind``
runs is refused ``DAEMON_UNAVAILABLE``, it never returns the new view under the
old principal block.  The swap itself is observed on the binding: no binding
ever pairs the old bearer with the new principal.  The hooks are events on the
fake daemon and on the refresh lock, not sleeps.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.gui.request.request_http.errors import retryable
from mobe.gui.request.request_http.server import RequestHttpServer
from mobe.kernel import ipc_errors
from mobe.kernel.impl.ipc import gui_host

from .support import (
    OTHER, OWNER, Gate, PhaseDaemon, get, gui_config, install_daemon, list_result,
    new_host, post, with_owner, write_home,
)


@pytest.mark.parametrize("change", ["none", "close", "owner", "phase", "restoring", "restart", "logout"])
def test_slow_targets_leave_other_gui_requests_responsive(tmp_path, monkeypatch, change):
    daemon = install_daemon(monkeypatch, tmp_path, phase="serving", owner=OWNER)
    host = new_host(tmp_path)
    started = threading.Event()
    release = threading.Event()
    expected = {"targets": []}

    def directory(params):
        assert params == {"kind": "user"}
        started.set()
        assert release.wait(10)
        return expected

    daemon.handlers["targets"] = directory
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(host, "targets", {"kind": "user"}, socket_path=daemon.socket_path, timeout=15)
        try:
            assert started.wait(5)
            probe = pool.submit(host, "ping", {"catalogReadiness": True}, socket_path=daemon.socket_path)
            assert probe.result(timeout=2)["owner"] == OWNER
            if change == "close":
                host.close()
            elif change == "owner":
                daemon.become_serving(OTHER)
            elif change == "phase":
                daemon.become_bootstrap()
            elif change == "restoring":
                daemon.phase = "restoring"
            elif change == "restart":
                daemon.become_serving(OWNER)
            elif change == "logout":
                host("auth.logout", {}, socket_path=daemon.socket_path)
        finally:
            release.set()
        if change == "none":
            assert pending.result(timeout=5) == expected
        else:
            with pytest.raises(ipc_errors.DaemonUnavailableError):
                pending.result(timeout=5)
    assert [m for m, _ in daemon.calls].count("targets") == 1


def test_host_counts_probes_and_discards_late_target_results(tmp_path, monkeypatch):
    daemon = install_daemon(monkeypatch, tmp_path, phase="serving", owner=OWNER)
    host = new_host(tmp_path)
    now = 20.0
    budgets = []

    def request(method, params=None, *, socket_path, timeout):
        nonlocal now
        budgets.append((method, timeout))
        now += 1.0 if method != "targets" else 3.0
        return daemon(method, params, socket_path=socket_path, timeout=timeout)

    monkeypatch.setattr(gui_host, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(gui_host, "daemon_request_once", request)
    with pytest.raises(ipc_errors.DaemonUnavailableError):
        host("targets", {}, socket_path=tmp_path / "another.sock")
    assert not budgets
    with pytest.raises(ipc_errors.IpcTimeoutError):
        host("targets", {}, socket_path=daemon.socket_path, timeout=5)
    assert budgets == [("ping", 2), ("onboarding.status", 2), ("targets", 3)]


@pytest.mark.parametrize("stage", ["before", "directory", "after"])
def test_targets_timeout_through_http_is_retryable(tmp_path, monkeypatch, stage):
    daemon = install_daemon(monkeypatch, tmp_path, phase="serving", owner=OWNER)
    host = new_host(tmp_path)
    server = RequestHttpServer(gui_config(tmp_path, owner=OWNER), request_once=host)
    server.start()
    now = 20.0
    reads = 0

    def request(method, params=None, *, socket_path, timeout):
        nonlocal now, reads
        if method == "targets":
            reads += 1
            if stage == "directory":
                now += 46
            return {"targets": []}
        if method == "onboarding.status" and stage == ("after" if reads else "before"):
            now += 46
        return daemon(method, params, socket_path=socket_path, timeout=timeout)

    try:
        monkeypatch.setattr(gui_host, "time", SimpleNamespace(monotonic=lambda: now))
        monkeypatch.setattr(gui_host, "daemon_request_once", request)
        status, payload = post(server, "targets", {"kind": "user"})
        assert status == 504
        assert payload["code"] == "IPC_TIMEOUT" and retryable(payload["code"])
        assert payload["dispatch"] == ("not-dispatched" if stage == "before" else "unknown")
        assert "result" not in payload
        assert reads == (0 if stage == "before" else 1)
    finally:
        server.shutdown()
        host.close()


def test_targets_advertise_a_bounded_multi_org_read():
    from mobe.core.edge.api.request_catalog.message.directory import TARGETS_SPEC

    assert TARGETS_SPEC.call_timeout_seconds == 45
    assert TARGETS_SPEC.retry == "safe"
    assert not TARGETS_SPEC.mutates


class RecordingServer(RequestHttpServer):
    @property
    def _binding(self):
        return self.__dict__["_current"]

    @_binding.setter
    def _binding(self, value):
        self.__dict__["_current"] = value
        self.__dict__.setdefault("history", []).append((value.token, value.config.owner, value.admit_after))
        self.__dict__.setdefault("at", []).append(time.monotonic())
        hook = self.__dict__.get("on_assign")
        if hook is not None:
            hook(value)


class ObservedLock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.contended = threading.Event()

    def __enter__(self):
        if self._lock.locked():
            self.contended.set()
        self._lock.acquire()
        return self

    def __exit__(self, *_exc):
        self._lock.release()


def _setup(tmp_path, cls=RequestHttpServer):
    daemon = PhaseDaemon(tmp_path / "home" / "state" / "daemon.sock", phase="serving", owner=OWNER)
    gate = Gate(daemon, "serving")
    write_home(tmp_path, owner=OWNER)
    server = cls(gui_config(tmp_path, owner=OWNER), request_once=gate)
    server.start()
    new_daemon = PhaseDaemon(daemon.socket_path, phase="serving", owner=OTHER, epoch="daemon-epoch-9")
    return gate, server, new_daemon, Gate(new_daemon, "serving")


def test_no_binding_ever_pairs_the_old_bearer_with_the_new_principal(tmp_path):
    gate, server, _new_daemon, new_gate = _setup(tmp_path, RecordingServer)
    try:
        old = server.token
        gate.close()
        server.rebind(with_owner(server.config, owner=OTHER), request_once=new_gate)
        history = server.history
        assert history[0][:2] == (old, OWNER)
        assert {(token, owner) for token, owner, _ in history} == {(old, OWNER), (server.token, OTHER)}
        assert server.token != old
        assert all(admit == float("-inf") or owner == OTHER for _, owner, admit in history[1:])
        assert history[-1][2] != float("inf")
    finally:
        server.shutdown()


def test_a_request_authenticated_before_the_change_is_refused_not_served_the_new_view(tmp_path):
    gate, server, new_daemon, new_gate = _setup(tmp_path)
    lock = ObservedLock()
    server._refresh_lock = lock
    in_fetch, release = threading.Event(), threading.Event()
    calls = []

    def hold():
        calls.append(1)
        if len(calls) == 1:
            in_fetch.set()
            assert release.wait(30)

    new_daemon.before["daemon.catalog"] = hold
    old = server.token
    answers: list = []
    gate.close()
    rebinding = threading.Thread(
        target=server.rebind,
        args=(with_owner(server.config, owner=OTHER),),
        kwargs={"request_once": new_gate},
    )
    racer = threading.Thread(target=lambda: answers.append(get(server, "/daemon/request", token=old)))
    try:
        rebinding.start()
        assert in_fetch.wait(30)
        racer.start()
        assert lock.contended.wait(30)
        release.set()
        rebinding.join(30)
        racer.join(30)
        assert not rebinding.is_alive() and not racer.is_alive()
        status, body = answers[0]
        assert status == 503 and body["code"] == "DAEMON_UNAVAILABLE", (status, body.get("code"))
        assert "principal" not in body and "backend" not in body
        status, body = get(server, "/daemon/request")
        assert status == 200 and body["principal"]["owner"] == OTHER and body["backend"]["owner"] == OTHER
        assert get(server, "/daemon/request", token=old)[0] == 401
    finally:
        release.set()
        rebinding.join(30)
        racer.join(30)
        server.shutdown()


def test_a_request_stamped_at_the_install_moment_is_refused(tmp_path):
    gate, server, new_daemon, new_gate = _setup(tmp_path, RecordingServer)
    new_daemon.handlers["conversations.list"] = list_result
    try:
        gate.close()
        server.rebind(with_owner(server.config, owner=OTHER), request_once=new_gate)
        installed_at = server.at[1]
        envelope = server._invoke("conversations.list", "http-at-install", installed_at, {}, None)
        assert envelope.status == 503 and envelope.code == "DAEMON_UNAVAILABLE"
        assert not new_gate.dispatched("conversations.list")
        late = server._invoke("conversations.list", "http-after", time.monotonic(), {}, None)
        assert late.status == 200, late.payload
    finally:
        server.shutdown()


def test_the_closed_binding_refuses_a_new_bearer_request_at_once(tmp_path):
    gate, server, _new_daemon, new_gate = _setup(tmp_path, RecordingServer)
    outcome: dict = {}

    def probe(value):
        if value.config.owner != OTHER or outcome:
            return
        caller = threading.Thread(target=lambda: outcome.setdefault("answer", get(server, "/readyz", token=value.token)))
        caller.start()
        caller.join(5)
        outcome["finished"] = not caller.is_alive()

    server.on_assign = probe
    try:
        gate.close()
        server.rebind(with_owner(server.config, owner=OTHER), request_once=new_gate)
        assert outcome["finished"] is True
        status, body = outcome["answer"]
        assert status == 503 and body["code"] == "DAEMON_UNAVAILABLE"
    finally:
        server.on_assign = None
        server.shutdown()


def test_an_old_bearer_never_sees_the_new_principal_over_http(tmp_path):
    gate, server, _new_daemon, new_gate = _setup(tmp_path, RecordingServer)
    old = server.token
    answers: list = []
    callers: list = []

    def at_new_principal(value):
        if value.config.owner != OTHER:
            return
        caller = threading.Thread(target=lambda: answers.append(get(server, "/daemon/request", token=old)))
        caller.start()
        callers.append(caller)

    server.on_assign = at_new_principal
    try:
        gate.close()
        server.rebind(with_owner(server.config, owner=OTHER), request_once=new_gate)
        for caller in callers:
            caller.join(30)
        assert callers and not any(caller.is_alive() for caller in callers)
        leaks = [body for status, body in answers if status == 200]
        assert not leaks, leaks[0].get("principal")
        assert {status for status, _ in answers} <= {401, 503}
        assert get(server, "/daemon/request", token=old)[0] == 401
    finally:
        server.on_assign = None
        server.shutdown()
