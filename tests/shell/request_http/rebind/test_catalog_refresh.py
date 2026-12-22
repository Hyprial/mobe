"""Catalog traffic through the admitted GUI host and the real HTTP projection."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import time

import httpx
import pytest

from mobe.gui.host.upstream import UpstreamClient
from mobe.gui.request.request_http.server import RequestHttpServer
from mobe.kernel import ipc_errors
from tests.shell.gui.host.support import host_config
from .support import OWNER, gui_config, install_daemon, list_result, new_host, write_home


@pytest.fixture
def entry(tmp_path, monkeypatch):
    write_home(tmp_path, owner=OWNER)
    daemon = install_daemon(monkeypatch, tmp_path, owner=OWNER, phase="serving")
    daemon.handlers["conversations.list"] = list_result
    readiness = {"onboarding": True, "inbox-service": True, "lark-service": True}
    monkeypatch.setattr(daemon, "readiness", readiness, raising=False)
    ping = daemon._ping
    monkeypatch.setattr(daemon, "_ping", lambda: {**ping(), "catalogReadiness": dict(readiness)})
    host = new_host(tmp_path)
    server = RequestHttpServer(gui_config(tmp_path, owner=OWNER), request_once=host, listen=False)
    server.start()
    try:
        yield daemon, server
    finally:
        server.shutdown()
        host.close()


def catalog_calls(daemon):
    return sum(method == "daemon.catalog" for method, _ in daemon.calls)


def invoke(server):
    return server._invoke("conversations.list", "test", time.monotonic(), {}, None)


def test_warm_requests_reuse_the_projection_even_after_two_seconds(entry):
    daemon, server = entry
    view = server._view
    time.sleep(2.01)
    assert invoke(server).status == 200
    assert server._ready("test", time.monotonic()).status == 200
    assert server._catalog("test", time.monotonic()).status == 200
    assert catalog_calls(daemon) == 1
    assert server._view is view


def test_a_daemon_without_readiness_is_looked_up_in_full_per_request(tmp_path, monkeypatch):
    write_home(tmp_path, owner=OWNER)
    daemon = install_daemon(monkeypatch, tmp_path, owner=OWNER, phase="serving")
    daemon.reports_readiness = False
    daemon.handlers["conversations.list"] = list_result
    host = new_host(tmp_path)
    server = RequestHttpServer(gui_config(tmp_path, owner=OWNER), request_once=host, listen=False)
    server.start()
    try:
        assert catalog_calls(daemon) == 1
        assert [invoke(server).status for _ in range(2)] == [200, 200]
        assert catalog_calls(daemon) == 3
    finally:
        server.shutdown()
        host.close()


@pytest.mark.parametrize("change", ["phase", "epoch", "readiness"])
def test_first_request_rechecks_before_dispatch_and_coalesces_refresh(entry, change):
    daemon, server = entry
    if change == "phase":
        daemon.phase = "reconciled"
    elif change == "epoch":
        daemon.epoch = "next"
    else:
        daemon.readiness["inbox-service"] = False
    daemon.overrides["conversations.list"] = {"state": "not-ready", "callable": False, "reason": "SERVICE_NOT_READY"}
    rendezvous = Barrier(4, timeout=10)
    daemon.before["daemon.catalog"] = rendezvous.wait

    def waiting_request():
        rendezvous.wait()
        return invoke(server)

    with ThreadPoolExecutor(4) as pool:
        requests = [pool.submit(waiting_request) for _ in range(3)]
        responses = [invoke(server), *(request.result() for request in requests)]
    daemon.before.clear()
    assert all(r.payload.get("code") == "HTTP_NOT_READY" for r in responses)
    assert not daemon.dispatched("conversations.list")
    assert catalog_calls(daemon) == 2
    daemon.epoch = "recovered"
    daemon.overrides.clear()
    assert invoke(server).status == 200
    assert catalog_calls(daemon) == 3


def test_old_binding_and_reordered_notices_cannot_replace_a_live_probe(entry):
    daemon, server = entry
    binding = server._binding
    assert not server.observe_catalog(daemon.epoch, daemon.phase, binding=binding)
    assert not server.observe_catalog("late", daemon.phase, binding=object())
    assert server.observe_catalog("next", "serving", binding=binding)
    assert invoke(server).status == 200
    assert server._view.backend.epoch == daemon.epoch
    assert catalog_calls(daemon) == 2


@pytest.mark.parametrize("change", ["owner", "status", "offline", "node", "version"])
def test_inconsistent_owner_or_failed_probe_cannot_dispatch(entry, change):
    daemon, server = entry
    if change == "owner":
        daemon.owner = "other"
    elif change == "status":
        daemon.handlers["onboarding.status"] = lambda _: {"owner": "other"}
    elif change == "offline":
        daemon.up = False
    else:
        ping = daemon._ping
        daemon._ping = lambda: {**ping(), "nodeId" if change == "node" else "version": "other"}
    assert invoke(server).dispatch == "not-dispatched"
    assert not daemon.dispatched("conversations.list")


def test_restore_gate_keeps_the_catalog_visible_but_refuses_business_dispatch(entry):
    daemon, server = entry
    daemon.epoch = "restarted"
    daemon.phase = "restoring"
    daemon.refusals["onboarding.status"] = ipc_errors.DaemonRestoringError("restore pending")
    daemon.overrides["conversations.list"] = {"state": "not-ready", "callable": False, "reason": "RESTORE_IN_PROGRESS"}
    ready = server._ready("test", time.monotonic())
    assert ready.payload["code"] == "DAEMON_RESTORING"
    assert ready.backend.phase == "restoring"
    catalog = server._catalog("test", time.monotonic())
    assert catalog.status == 200 and catalog.backend.phase == "restoring"
    assert not server.current_view().routes["auth.logout"].callable
    assert invoke(server).payload["data"] == {"reason": "RESTORE_IN_PROGRESS"}
    assert not daemon.dispatched("conversations.list")
    daemon.phase = "serving"
    assert invoke(server).payload["code"] == "DAEMON_UNAVAILABLE"
    daemon.refusals.clear()
    daemon.overrides.clear()
    assert invoke(server).status == 200
    assert catalog_calls(daemon) == 3


@pytest.mark.parametrize("endpoint", ["ready", "catalog", "invoke"])
def test_rebind_after_admission_blocks_probes_on_the_replacement_even_at_same_epoch(entry, tmp_path, monkeypatch, endpoint):
    daemon, server = entry
    original_admit = server._admit
    replacement = new_host(tmp_path)
    old_view = server.current_view()

    def switch(started):
        binding = original_admit(started)
        server.rebind(server.config, request_once=replacement)
        assert catalog_calls(daemon) == 2
        assert server.current_view() is not old_view
        daemon.calls.clear()
        return binding

    try:
        monkeypatch.setattr(server, "_admit", switch)
        result = invoke(server) if endpoint == "invoke" else getattr(server, f"_{endpoint}")("test", time.monotonic())
        assert result.payload["code"] == "DAEMON_UNAVAILABLE"
        assert daemon.calls == []
    finally:
        replacement.close()


def test_partial_readiness_cannot_be_installed(entry):
    daemon, server = entry
    del daemon.readiness["inbox-service"]
    assert invoke(server).dispatch == "not-dispatched"
    assert not daemon.dispatched("conversations.list")


def test_phase_change_during_catalog_read_retries_before_installing(entry):
    daemon, server = entry
    daemon.epoch = "restarted"
    daemon.before["daemon.catalog"] = lambda: setattr(daemon, "phase", "reconciled")
    result = invoke(server)
    assert result.status == 200
    assert result.backend.phase == "reconciled"
    assert catalog_calls(daemon) == 3


def test_response_keeps_the_admitting_snapshot_when_rendered_late(entry):
    from mobe.gui.request.request_http.app import _render

    daemon, server = entry
    original = daemon.epoch
    completed = invoke(server)
    daemon.epoch = "restarted"
    assert invoke(server).backend.epoch == daemon.epoch
    response = _render(server, completed, "test", "conversations.list")
    assert response.headers["x-mobe-backend-epoch"] == original


def test_response_headers_survive_the_session_relay_and_use_raw_phase(entry):
    daemon, server = entry
    daemon.phase = "reconciled"

    async def check():
        client = UpstreamClient(transport=httpx.ASGITransport(app=server.asgi_app()))
        try:
            config = host_config(upstream_token=server.token)
            for path, body in [("/readyz", None), ("/daemon/request", None),
                               ("/daemon/request/conversations.list", b"{}"),
                               ("/daemon/request/conversations.list", b'{"unexpected":true}')]:
                result = await client.relay(
                    config, path=path, method="GET" if body is None else "POST",
                    incoming_request_id=None, body=body, write=False,
                    pinned_digest=server._startup_http, expected_method="conversations.list" if body else None,
                    fallback_request_id="test",
                )
                assert result.status == (400 if body and b"unexpected" in body else 200)
                assert result.headers["x-mobe-backend-epoch"] == daemon.epoch
                assert result.headers["x-mobe-backend-phase"] == "reconciled"
        finally:
            await client.aclose()

    asyncio.run(check())
