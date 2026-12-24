"""Session store, eviction and the same-origin rule (ports of the Node host cases)."""

from __future__ import annotations

import asyncio
import itertools
import json

import pytest
from fastapi import Request

from mobe.gui.host.envelope import (
    HostFailure,
    failure_reply,
    json_object,
    new_request_id,
    single_header,
    success_reply,
)
from mobe.gui.host.session import (
    MAX_SESSIONS_PER_VIEW,
    GuiSession,
    SessionAuthority,
    SessionMethod,
    SessionStore,
    View,
    require_same_origin,
)
from tests.shell.gui.host.support import GRANT, FakeClock, host_config

HOUR_MS = 60 * 60_000


def authority(phase: str = "ready") -> SessionAuthority:
    return SessionAuthority(
        driver="daemon",
        phase=phase,
        catalog_digest="sha256:catalog",
        declaration_digest="sha256:declaration",
        backend_epoch="epoch-1",
        http_contract_version=1,
        catalog_version="1",
        methods=(SessionMethod(name="onboarding.status", mutates=False, callable=True, state="available"),),
    )


def store(clock: FakeClock | None = None, **overrides: object) -> tuple[SessionStore, FakeClock]:
    clock = clock or FakeClock()
    counter = itertools.count(1)
    return (
        SessionStore(host_config(**overrides), clock=clock, tokens=lambda: f"token-{next(counter)}"),
        clock,
    )


def failure_of(call) -> HostFailure:
    with pytest.raises(HostFailure) as caught:
        call()
    return caught.value


def mint(sessions: SessionStore, phase: str = "ready") -> GuiSession:
    status, issued = sessions.mint(GRANT, authority(phase))
    assert status == "ok" and issued is not None
    return issued


def test_refresh_keeps_bootstrap_sessions_independent() -> None:
    sessions, _ = store()
    first = mint(sessions, "bootstrap")
    following = sessions.refresh(first.view, authority("bootstrap"))
    assert first.phase == following.phase == "bootstrap"
    assert first.view == following.view
    assert first.generation != following.generation and first.csrf != following.csrf
    for issued in (first, following):
        assert sessions.validate(issued.view, issued.generation) is issued
        assert sessions.status(issued.view, issued.generation) == {"current": True}
        assert sessions.csrf_matches(issued, issued.csrf)
        assert not sessions.csrf_matches(issued, None)
    assert not sessions.csrf_matches(following, first.csrf)
    assert not sessions.csrf_matches(first, following.csrf)


def test_mismatched_credentials_and_generations_have_the_same_refusal() -> None:
    sessions, _ = store()
    first = mint(sessions)
    sessions._views.append(View("second-view"))
    second = sessions.refresh("second-view", authority())
    for view, generation in (
        (None, first.generation), ("wrong", first.generation), (first.view, None),
        (first.view, "wrong"), (first.view, second.generation), (second.view, first.generation),
    ):
        refused = failure_of(lambda: sessions.validate(view, generation))
        assert (refused.status, refused.code, refused.message, refused.dispatch) == (
            401, "SESSION_REQUIRED", "a live GUI session is required", "not-dispatched",
        )
    assert sessions.status(second.view, first.generation) == {"current": False, "reason": "evicted"}
    assert failure_of(lambda: sessions.status("wrong", first.generation)).code == "SESSION_REQUIRED"


def test_binding_sequence_classifies_eviction_without_authorizing_a_generation() -> None:
    sessions, _ = store()
    first = mint(sessions)
    latest = first
    for _ in range(79):
        latest = sessions.refresh(first.view, authority())
    assert sessions.active_count == MAX_SESSIONS_PER_VIEW
    assert sessions.status(first.view, first.generation) == {"current": False, "reason": "evicted"}
    prefix, _, _ = first.generation.partition(".")
    forged = f"{prefix}.unissued"
    assert sessions.status(first.view, forged) == {"current": False, "reason": "evicted"}
    assert failure_of(lambda: sessions.validate(first.view, forged)).code == "SESSION_REQUIRED"
    assert failure_of(lambda: sessions.status("wrong", forged)).code == "SESSION_REQUIRED"
    sessions.invalidate_business_sessions()
    assert sessions.status(first.view, first.generation) == {"current": False}
    assert sessions.status(first.view, latest.generation) == {"current": False}
    renewed = sessions.refresh(first.view, authority())
    assert renewed.view == first.view
    assert renewed.generation.partition(".")[0] != prefix
    sessions.revoke_view(renewed)
    assert failure_of(lambda: sessions.status(first.view, forged)).code == "SESSION_REQUIRED"


def test_sessions_and_view_outlive_the_old_time_limit_but_do_not_survive_restart() -> None:
    sessions, clock = store()
    first = mint(sessions)
    for _ in range(30):
        clock.advance(24 * HOUR_MS)
        assert sessions.status(first.view, first.generation) == {"current": True}
    sessions.invalidate_business_sessions()
    clock.advance(24 * HOUR_MS)
    assert sessions.refresh(first.view, authority()).view == first.view
    restarted, _ = store()
    assert failure_of(lambda: restarted.refresh(first.view, authority())).code == "SESSION_REQUIRED"


def test_a_session_pins_the_method_list_it_was_minted_with() -> None:
    sessions, _ = store()
    issued = mint(sessions)
    assert list(issued.methods) == ["onboarding.status"]
    assert issued.methods["onboarding.status"].mutates is False


def test_the_launch_grant_is_exact_one_use_and_expires() -> None:
    sessions, _ = store(launch_ttl_ms=1_000)
    assert sessions.mint("wrong", authority()) == ("invalid", None)
    mint(sessions)
    assert sessions.mint(GRANT, authority()) == ("used", None)
    fresh, clock = store(launch_ttl_ms=1_000)
    clock.advance(1_001)
    assert fresh.mint(GRANT, authority()) == ("expired", None)


def test_slow_start_grant_expiry_begins_only_when_publication_appears(tmp_path) -> None:
    publication = tmp_path / "launch.ready"
    sessions, clock = store(
        launch_ttl_ms=1_000, publication_path=str(publication), handoff_path=str(tmp_path / "launch.url")
    )
    clock.advance(1_501)
    assert sessions.grant_status(GRANT) == "expired"
    publication.write_text("published\n")
    clock.advance(99)
    assert sessions.grant_status(GRANT) == "ok"
    clock.advance(1_000)
    assert sessions.grant_status(GRANT) == "expired"


def test_activation_reports_the_expiry_only_once_publication_exists(tmp_path) -> None:
    publication = tmp_path / "launch.ready"
    sessions, clock = store(launch_ttl_ms=1_000, publication_path=str(publication))
    assert sessions.activate_launch_grant() is None
    publication.write_text("published\n")
    assert sessions.activate_launch_grant() == clock.now_ms() + 1_000
    clock.advance(500)
    assert sessions.activate_launch_grant() == clock.now_ms() + 500


def origin_check(host: str | None, origin: str | None = None, site: str | None = None, *,
                 port: int = 4173, require: bool = False) -> str:
    return require_same_origin(
        host=host, origin=origin, fetch_site=site, listener_port=port, require_origin=require
    )


@pytest.mark.parametrize(
    "host",
    [
        None,
        "",
        "example.com:4173",
        "localhost:9999",
        "127.0.0.1",
        "127.0.0.1:4173/x",
        "user@127.0.0.1:4173",
        "127.0.0.1:4173?x=1",
        "[::1",
        "0.0.0.0:4173",
        "127.0.0.1:abc",
    ],
)
def test_the_host_header_must_name_this_loopback_listener(host: str | None) -> None:
    refused = failure_of(lambda: origin_check(host))
    assert (refused.status, refused.code, refused.dispatch) == (403, "HTTP_HOST_DENIED", "not-dispatched")


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1:4173", "http://127.0.0.1:4173"),
        ("localhost:4173", "http://localhost:4173"),
        ("LOCALHOST:4173", "http://localhost:4173"),
        ("[::1]:4173", "http://[::1]:4173"),
    ],
)
def test_a_loopback_host_yields_its_origin(host: str, expected: str) -> None:
    assert origin_check(host) == expected
    assert origin_check(host, origin=expected) == expected


def test_origin_is_required_only_when_asked_and_must_match_exactly() -> None:
    assert origin_check("127.0.0.1:4173") == "http://127.0.0.1:4173"
    assert failure_of(lambda: origin_check("127.0.0.1:4173", require=True)).code == "ORIGIN_REQUIRED"
    for bad in ("http://hostile.invalid", "http://localhost:4173", "http://127.0.0.1:4173/", "null"):
        refused = failure_of(lambda bad=bad: origin_check("127.0.0.1:4173", origin=bad))
        assert (refused.status, refused.code) == (403, "ORIGIN_REJECTED")


def test_fetch_metadata_may_only_say_same_origin_or_none() -> None:
    assert origin_check("127.0.0.1:4173", site="same-origin")
    assert origin_check("127.0.0.1:4173", site="none")
    for bad in ("cross-site", "same-site", ""):
        refused = failure_of(lambda bad=bad: origin_check("127.0.0.1:4173", site=bad))
        assert refused.code == "ORIGIN_REJECTED"


def scope(headers: list[tuple[str, str]], method: str = "POST", path: str = "/daemon/session") -> dict:
    return {
        "type": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in headers],
        "server": ("127.0.0.1", 4173),
    }


def request_with(chunks: list[bytes], headers: list[tuple[str, str]]) -> Request:
    messages = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks or [b""])
    ]

    async def receive() -> dict:
        return messages.pop(0)

    return Request(scope(headers), receive)


JSON_TYPE = ("content-type", "application/json")


def test_a_repeated_or_empty_header_reads_as_absent() -> None:
    request = request_with([b"{}"], [("x-a", "1"), ("x-a", "2"), ("x-b", ""), ("x-c", "ok"), JSON_TYPE])
    assert single_header(request.headers, "x-a") is None
    assert single_header(request.headers, "x-b") is None
    assert single_header(request.headers, "x-c") == "ok"
    assert request.headers.getlist("x-a") == ["1", "2"]
    assert request.headers.getlist("x-b") == [""]
    assert single_header(request.headers, "x-missing") is None


def test_the_request_reads_a_json_object_and_keeps_the_exact_bytes() -> None:
    request = request_with([b'{"a": ', b"1}"], [JSON_TYPE])
    value, raw = asyncio.run(json_object(request, 1_024))
    assert value == {"a": 1} and raw == b'{"a": 1}'


@pytest.mark.parametrize(
    ("headers", "chunks", "status", "code"),
    [
        ([("content-type", "text/plain")], [b"{}"], 415, "HTTP_UNSUPPORTED_MEDIA_TYPE"),
        ([], [b"{}"], 415, "HTTP_UNSUPPORTED_MEDIA_TYPE"),
        ([JSON_TYPE], [b"nope"], 400, "INVALID_REQUEST"),
        ([JSON_TYPE], [b"[]"], 400, "INVALID_REQUEST"),
        ([JSON_TYPE], [b'"text"'], 400, "INVALID_REQUEST"),
        ([JSON_TYPE], [b"\xff"], 400, "INVALID_REQUEST"),
        ([JSON_TYPE, ("content-length", "9999")], [b"{}"], 413, "HTTP_REQUEST_TOO_LARGE"),
        ([JSON_TYPE], [b"x" * 600, b"y" * 600], 413, "HTTP_REQUEST_TOO_LARGE"),
    ],
)
def test_framing_failures_are_host_refusals_with_the_method(headers, chunks, status, code) -> None:
    request = request_with(chunks, headers)
    refused = failure_of(lambda: asyncio.run(json_object(request, 1_000, "agent.list")))
    assert (refused.status, refused.code, refused.method, refused.dispatch) == (
        status,
        code,
        "agent.list",
        "not-dispatched",
    )


def test_a_declared_oversize_body_is_refused_before_it_is_read() -> None:
    consumed: list[int] = []

    async def receive() -> dict:
        consumed.append(1)
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request(scope([JSON_TYPE, ("content-length", "2000")]), receive)
    assert failure_of(lambda: asyncio.run(json_object(request, 1_000))).code == "HTTP_REQUEST_TOO_LARGE"
    assert consumed == []


def test_failure_and_success_envelopes_have_the_published_shape() -> None:
    refused = HostFailure(409, "CATALOG_MISMATCH", "drift", method="agent.list", data={"upstreamCode": "X"})
    reply = failure_reply("gui-1", refused)
    assert reply.status_code == 409
    assert json.loads(reply.body) == {
        "schemaVersion": 1,
        "ok": False,
        "requestId": "gui-1",
        "code": "CATALOG_MISMATCH",
        "message": "drift",
        "dispatch": "not-dispatched",
        "method": "agent.list",
        "data": {"upstreamCode": "X"},
    }
    headers = dict(reply.headers)
    assert headers["content-type"] == "application/json; charset=utf-8"
    assert headers["cache-control"] == "no-store"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-mobe-request-id"] == "gui-1"

    bare = json.loads(failure_reply("gui-2", HostFailure(500, "HOST_INTERNAL_ERROR", "x")).body)
    assert "method" not in bare and "data" not in bare

    ok = success_reply("gui-3", {"revoked": True})
    assert json.loads(ok.body) == {"schemaVersion": 1, "ok": True, "requestId": "gui-3", "revoked": True}
    assert "set-cookie" not in dict(ok.headers)


def test_host_request_ids_are_prefixed_and_unique() -> None:
    first, second = new_request_id(), new_request_id()
    assert first.startswith("gui-") and first != second


def test_a_failure_copy_changes_only_what_is_named() -> None:
    original = HostFailure(502, "UPSTREAM_UNAVAILABLE", "lost", data={"k": 1})
    changed = original.but(dispatch="unknown", method="agent.create")
    assert (changed.status, changed.code, changed.message, changed.data) == (502, "UPSTREAM_UNAVAILABLE", "lost", {"k": 1})
    assert (changed.dispatch, changed.method) == ("unknown", "agent.create")
    assert original.dispatch == "not-dispatched" and original.method is None
