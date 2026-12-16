"""Independent local IPC clients over a real daemon and OrgFS, without maintenance ticks."""

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.service_grants import service
from mobe.kernel import RequestPortError, daemon_request_once, ipc_errors
from tests.daemon.service_grants.binding import commit_login
from tests.daemon.service_grants.enforcement._support import ALICE_NODE, ORG, PORT, Harness
from tests.daemon.service_grants.enforcement.wiring._app import Daemon


PARAMS = {"org": ORG, "port": PORT, "device": "@members"}


@pytest.fixture
def serving(tmp_path, monkeypatch):
    harness = Harness(tmp_path)
    harness.publish(ALICE_NODE)
    daemon = Daemon(tmp_path, harness)
    app = daemon.app
    app._restore_done.set()
    monkeypatch.setattr(app, "_start_maintenance_scheduler", lambda: None)
    app._start_server()
    thread = threading.Thread(target=app._serve, daemon=True)
    thread.start()

    def call(method, params):
        return daemon_request_once(method, params, socket_path=app.socket_path, timeout=10)

    try:
        yield app, call
    finally:
        app.stop_event.set()
        app._server.close()
        thread.join(timeout=5)
        app._close_ipc_clients()
        if app._accept_reserve_fd is not None:
            os.close(app._accept_reserve_fd)
            app._accept_reserve_fd = None
        app._ipc_request_owner.close(1.0)
        app._dispatch_diagnostics.close(1.0)
        daemon.close()
        harness.close()


class _ObservedLock:
    """Signal contention so the first client can finish without waiting for a timeout."""

    def __init__(self):
        self.lock = threading.Lock()
        self.contended = threading.Event()

    def acquire(self, *, timeout):
        if self.lock.acquire(blocking=False):
            return True
        self.contended.set()
        return self.lock.acquire(timeout=timeout)

    def release(self):
        self.lock.release()


def _overlap(app, call, monkeypatch, method, params, *, first_method="service.grant", first_params=PARAMS):
    writer = _ObservedLock()
    monkeypatch.setattr(app, "_service_grant_writer", writer, raising=False)
    reached = threading.Event()
    release = threading.Event()
    put = OrgFsDirectoryStore.put_service_grant

    def pause_first(store, org, owner, grant_id, record):
        if not reached.is_set():
            reached.set()
            assert release.wait(8)
        return put(store, org, owner, grant_id, record)

    monkeypatch.setattr(OrgFsDirectoryStore, "put_service_grant", pause_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(call, first_method, first_params)
        try:
            assert reached.wait(5), first.result(timeout=1)
            second = pool.submit(call, method, params)
            second.add_done_callback(lambda _: writer.contended.set())
            assert writer.contended.wait(5)
        finally:
            release.set()
        return first.result(timeout=5), second.result(timeout=5)


def test_renewal_cannot_resurrect_a_revoked_id(serving, monkeypatch):
    app, call = serving
    original = call("service.grant", PARAMS)["grant"]["grantId"]
    renewal, revoke = _overlap(app, call, monkeypatch, "service.revoke", {"org": ORG, "grantId": original})
    assert renewal["updated"] and renewal["grant"]["grantId"] == original
    assert revoke == {"grantId": original, "revoked": True}
    [row] = call("service.grants", {"org": ORG, "includeRevoked": True})["granted"]
    assert row["grantId"] == original
    assert row["effective"] is False and row["revokedAtMs"] is not None
    replacement = call("service.grant", PARAMS)
    assert not replacement["updated"] and replacement["grant"]["grantId"] != original


def test_concurrent_first_grants_share_one_effective_id(serving, monkeypatch):
    app, call = serving
    first, second = _overlap(app, call, monkeypatch, "service.grant", PARAMS)
    rows = call("service.grants", {"org": ORG})["granted"]
    assert len(rows) == 1
    assert rows[0]["grantId"] == first["grant"]["grantId"] == second["grant"]["grantId"]
    assert not first["updated"] and second["updated"]


@pytest.mark.parametrize("change", ["expiry", "login"])
def test_waiting_grant_rechecks_authority_and_expiry_before_selection(serving, monkeypatch, change):
    app, call = serving
    clock = [100]
    monkeypatch.setattr(service, "_now_ms", lambda: clock[0])
    writer = _ObservedLock()
    monkeypatch.setattr(app, "_service_grant_writer", writer, raising=False)
    selected = threading.Event()
    current = service.ServiceGrantService._current

    def observe(*args, **kwargs):
        selected.set()
        return current(*args, **kwargs)

    monkeypatch.setattr(service.ServiceGrantService, "_current", observe)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with writer.lock:
            pending = pool.submit(call, "service.grant", {**PARAMS, "expiresAtMs": 101})
            pending.add_done_callback(lambda _: writer.contended.set())
            assert writer.contended.wait(5)
            if change == "expiry":
                clock[0] = 101
            else:
                commit_login(app.mobe_home, 2)
        with pytest.raises(RequestPortError) as refused:
            pending.result(timeout=5)
    assert refused.value.code == (ipc_errors.INVALID_ARGUMENT if change == "expiry" else ipc_errors.SERVICE_NOT_AUTHORIZED)
    assert not selected.is_set()
    assert call("service.grants", {"org": ORG, "includeRevoked": True})["granted"] == []


def test_waiting_grant_selects_a_new_id_after_revoke(serving, monkeypatch):
    app, call = serving
    original = call("service.grant", PARAMS)["grant"]["grantId"]
    revoke, replacement = _overlap(
        app, call, monkeypatch, "service.grant", PARAMS,
        first_method="service.revoke", first_params={"org": ORG, "grantId": original},
    )
    assert revoke["revoked"] is True
    assert not replacement["updated"] and replacement["grant"]["grantId"] != original
    assert call("service.grants", {"org": ORG})["granted"] == [replacement["grant"]]


def test_busy_writer_refuses_only_writes_and_releases_before_notification(serving, monkeypatch):
    app, call = serving
    notifications = []
    monkeypatch.setattr(app, "_service_admission_changed", lambda method: notifications.append(
        (method, app._service_grant_writer.locked())
    ))
    grant = call("service.grant", PARAMS)["grant"]
    revoke = {"org": ORG, "grantId": grant["grantId"]}
    monkeypatch.setattr(service, "_WRITER_TIMEOUT_SECONDS", 0.01)
    with app._service_grant_writer:
        for method, params in (("service.grant", PARAMS), ("service.revoke", revoke)):
            with pytest.raises(RequestPortError) as refused:
                call(method, params)
            assert refused.value.code == ipc_errors.SERVICE_UNAVAILABLE
        assert call("service.grants", {"org": ORG})["granted"] == [grant]
    assert call("service.revoke", revoke)["revoked"] is True
    assert notifications == [("service.grant", False), ("service.revoke", False)]
