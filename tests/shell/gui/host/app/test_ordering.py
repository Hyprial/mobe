"""Order and atomicity the contract pins: one grant wins a race, the second authenticate, refresh before probe."""

from __future__ import annotations

import asyncio
import base64
import io
import sys
import threading
import time
from typing import Any

import httpx
import pytest

from mobe.gui.host import app
from mobe.gui.host.session import SessionStore, random_token
from tests.shell.gui.host.test_session import authority
from tests.shell.gui.host.support import (
    GRANT,
    FakeClock,
    FakeUpstream,
    Reply,
    host_config,
    run_gateway,
)

RACERS = 8


def decoded_length(token: str) -> int:
    return len(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))


def test_concurrent_requests_with_one_grant_yield_exactly_one_session() -> None:
    upstream = FakeUpstream()
    arrived = 0
    barrier: asyncio.Event | None = None

    class Rendezvous(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal arrived
            if request.url.path == "/readyz":
                arrived += 1
                if arrived == RACERS:
                    barrier.set()
                await asyncio.wait_for(barrier.wait(), 10)
            return upstream.handle(request)

    async def scenario(gateway) -> list[Any]:
        nonlocal barrier
        barrier = asyncio.Event()
        return await asyncio.gather(*(gateway.open() for _ in range(RACERS)))

    opened = run_gateway(scenario, upstream=Rendezvous())
    statuses = sorted(o.reply.status for o in opened)
    assert statuses == [200] + [403] * (RACERS - 1)
    assert {o.reply.json["code"] for o in opened if o.reply.status != 200} == {"LAUNCH_GRANT_INVALID"}


def test_grant_consumption_is_atomic_across_threads() -> None:
    class SlowClock(FakeClock):
        def now_ms(self) -> int:
            time.sleep(0.01)
            return super().now_ms()

    store = SessionStore(host_config(), clock=SlowClock())
    start = threading.Barrier(RACERS)
    results: list[str] = []

    def consume() -> None:
        start.wait()
        results.append(store.mint(GRANT, authority())[0])

    threads = [threading.Thread(target=consume) for _ in range(RACERS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == ["ok"] + ["used"] * (RACERS - 1)


def test_every_secret_the_host_mints_is_32_random_bytes() -> None:
    tokens = {random_token() for _ in range(200)}
    assert len(tokens) == 200
    assert {decoded_length(token) for token in tokens} == {32}

    async def scenario(gateway) -> Any:
        return await gateway.open()

    opened = run_gateway(scenario)
    session = opened.session
    for value in (session["view"], session["generation"].split(".", 1)[1], session["csrf"]):
        assert decoded_length(value) == 32, value


def test_a_session_revoked_while_the_body_is_read_is_never_relayed() -> None:
    upstream = FakeUpstream()

    async def scenario(gateway) -> Reply:
        opened = await gateway.open()
        sent = {"origin": gateway.origin, "content-type": "application/json", **opened.headers()}

        async def body():
            yield b"{"
            revoked = await gateway.call("/daemon/session/logout", method="POST", body={}, headers=opened.headers())
            assert revoked.status == 200
            yield b"}"

        return Reply(await gateway.client.post("/daemon/request/agent.create", headers=sent, content=body()))

    reply = run_gateway(scenario, upstream=upstream)
    assert (reply.status, reply.json["code"], reply.json["dispatch"]) == (401, "SESSION_REQUIRED", "not-dispatched")
    assert upstream.posts() == []


@pytest.mark.parametrize("fault", ["log", "reply", "fallback-log"])
def test_a_write_revoked_after_handoff_keeps_its_dispatch_if_error_handling_fails(monkeypatch, fault) -> None:
    upstream = FakeUpstream()
    path = "/daemon/request/agent.create"
    reply_to_failure = app.failure_reply

    def fail_once(request_id, failure, headers=None):
        if failure.code == "SESSION_REQUIRED":
            raise RuntimeError("synthetic response fault")
        return reply_to_failure(request_id, failure, headers)

    def failed_logger(message):
        raise RuntimeError("synthetic log fault")

    async def handle(request: httpx.Request) -> httpx.Response:
        reply = upstream.handle(request)
        if request.url.path == path:
            received.set()
            await release.wait()
        return reply

    async def scenario(gateway) -> Reply:
        opened = await gateway.open()
        assert opened.reply.status == 200
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            pending = tasks.create_task(gateway.call(path, method="POST", body={}, headers=opened.headers()))
            await received.wait()
            assert (await gateway.call(
                "/daemon/session/logout", method="POST", body={}, headers=opened.headers()
            )).status == 200
            with monkeypatch.context() as patch:
                if fault == "log":
                    closed = io.StringIO()
                    closed.close()
                    patch.setattr(sys, "stderr", closed)
                else:
                    patch.setattr(app, "failure_reply", fail_once)
                    if fault == "fallback-log":
                        patch.setattr(app.LOG, "error", failed_logger)
                release.set()
                return await pending

    async def drive(gateway) -> Reply:
        nonlocal received, release
        received, release = asyncio.Event(), asyncio.Event()
        return await scenario(gateway)

    received: asyncio.Event
    release: asyncio.Event
    reply = run_gateway(drive, upstream=httpx.MockTransport(handle))
    expected = (401, "SESSION_REQUIRED") if fault == "log" else (500, "HOST_INTERNAL_ERROR")
    assert (reply.status, reply.json["code"]) == expected
    assert reply.json["dispatch"] == "unknown" and reply.json["method"] == "agent.create"
    assert "synthetic" not in reply.raw and [r.url.path for r in upstream.posts()] == [path]


def test_an_unexpected_failure_before_handoff_does_not_mark_a_write_as_sent(monkeypatch) -> None:
    upstream = FakeUpstream()

    def refused_before_send(*args, **kwargs):
        raise RuntimeError("synthetic request build fault")

    async def scenario(gateway) -> Reply:
        opened = await gateway.open()
        assert opened.reply.status == 200
        with monkeypatch.context() as patch:
            patch.setattr(httpx.AsyncClient, "build_request", refused_before_send)
            status, headers, body = await gateway.raw(
                b"/daemon/request/agent.create", method="POST", body=b"{}",
                headers={**opened.headers(), "content-type": "application/json"},
            )
        return Reply(httpx.Response(status, headers=headers, content=body))

    reply = run_gateway(scenario, upstream=upstream)
    assert (reply.status, reply.json["code"], reply.json["dispatch"]) == (500, "HOST_INTERNAL_ERROR", "not-dispatched")
    assert upstream.posts() == [] and "synthetic" not in reply.raw


def test_refresh_checks_the_view_credential_before_it_probes_the_upstream() -> None:
    upstream = FakeUpstream()

    async def scenario(gateway) -> list[tuple[int, str]]:
        await gateway.open()
        seen = len(upstream.captured)
        upstream.ready_status = 503
        outcomes = []
        for headers in (
            {},
            {"cookie": "mobe_gui_control=legacy"},
            {"x-mobe-view": "wrong"},
        ):
            reply = await gateway.call("/daemon/session", method="POST", body={}, headers=headers)
            outcomes.append((reply.status, reply.json["code"]))
        assert len(upstream.captured) == seen
        return outcomes

    assert run_gateway(scenario, upstream=upstream) == [(401, "SESSION_REQUIRED")] * 3
