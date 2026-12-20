# Decision 2026-12-20: the deadline test starts its fake clock at a whole number of seconds after the
# real clock. The server computes budget - (now - start); with a fractional start, (start + 90) - start
# can round below 90, leaving a positive budget in the "expired" case (about 1 in 10 start values under
# 600 s of uptime, as on fresh CI runners), so the send was dispatched. Integral floats keep it exact.
"""HTTP target syntax, trusted sender and fresh directory admission for member messages."""

from dataclasses import replace
import json
import time
from types import SimpleNamespace

import pytest

from mobe.gui.request.request_http import server as carrier
from mobe.kernel import SchemaValidator, is_user_id_segment
from tests.shell.request_http.test_identity import OWNER_USER, _server
from tests.shell.request_http.test_server import _config, _entries, _fake, _http

PEER = "user:u.ou_" + "a" * 32
SELF = "user:u.00000000-0000-4000-8000-000000000001"
AGENT = "agent:owner:node:worker"
BODY = {"message": "hello", "summary": "hello", "idempotencyKey": "x" * 43}
REMOTE = {
    "targetKind": "user", "targetUri": PEER, "actor": PEER, "status": "unknown",
    "deliverable": True, "orgs": ["group-shared"],
}
LOCAL = {**REMOTE, "actor": SELF, "targetUri": SELF, "status": "local-inbox"}


def _receipt(params):
    return {
        "ok": True, "actingPrincipal": params["actor"], "operationId": params["idempotencyKey"],
        "conversationId": params.get("conversationId", "dc.default"), "messageId": "m1",
        "deliveries": [{"target": params["to"][0], "messageId": "m1", "accepted": True, "queued": True}],
    }


def test_http_uid_syntax_tracks_the_kernel_and_keeps_one_target():
    route = _server([])._view.routes["message.send"]
    validator = SchemaValidator(route.params_schema)
    for uid in (
        "u.ou_" + "a" * 16, "u.ou_" + "b" * 64, "u.ou_" + "c" * 15, "u.ou_" + "d" * 65,
        SELF[5:], SELF[5:] + "x", "u.ou_" + "A" * 32, "u.name", "owner", PEER[5:] + "\n",
    ):
        assert validator.is_valid({**BODY, "to": [f"user:{uid}"]}) == is_user_id_segment(uid)
    for targets in ([], [SELF, PEER], [PEER, AGENT], [PEER[5:]], [PEER + ":alias"], [None]):
        assert not validator.is_valid({**BODY, "to": targets})
    assert validator.is_valid({**BODY, "to": [AGENT]})


def test_http_listener_checks_the_current_user_directory_before_each_send(tmp_path):
    snapshot, _ = _fake(_entries())
    calls = []
    rows = [LOCAL, REMOTE]

    def request(name, params, **kwargs):
        if name in {"ping", "daemon.catalog"}:
            return snapshot(name, params, **kwargs)
        calls.append((name, dict(params)))
        return {"targets": rows} if name == "targets" else _receipt(params)

    server = carrier.RequestHttpServer(_config(tmp_path), request_once=request)
    server.start()
    try:
        def submit(target, **extra):
            status, _, raw = _http(
                server, "POST", "/daemon/request/message.send", token=server.token,
                body={**BODY, "to": [target], **extra},
            )
            return status, json.loads(raw)

        status, result = submit(PEER)
        assert status == 200 and result["result"]["conversationId"] == "dc.default"
        assert calls == [("targets", {"kind": "user"}), ("message.send", {**BODY, "to": [PEER], "actor": OWNER_USER})]
        rows.remove(REMOTE)
        for target in (SELF, PEER):
            _, result = submit(target, conversationId="dc.default")
            assert (result["code"], result["dispatch"]) == ("TARGET_UNRESOLVED", "not-dispatched")
        assert calls[2:] == [("targets", {"kind": "user"})] * 2
        assert submit(AGENT, conversationId="dc.agent")[0] == 200
        assert calls[4:] == [("message.send", {**BODY, "to": [AGENT], "actor": OWNER_USER, "conversationId": "dc.agent"})]
    finally:
        server.shutdown()


@pytest.mark.parametrize("extra", [
    {"actor": OWNER_USER}, {"actor": PEER}, {"from": PEER}, {"sessionRef": "claimed"},
    {"onBehalfOf": AGENT}, {"role": "worker"}, {"resourcePaths": ["local"]},
    {"to": ["user:owner"]}, {"to": [PEER + "\n"]}, {"to": [AGENT, PEER]}, {"idempotencyKey": "short"},
])
def test_http_invalid_member_send_never_reads_the_directory_or_dispatches(extra):
    calls = []
    response = _server(calls)._invoke("message.send", "test", time.monotonic(), {**BODY, "to": [PEER], **extra}, None)
    assert response.code == ("PRINCIPAL_MISMATCH" if "actor" in extra else "INVALID_ARGUMENT")
    assert response.dispatch == "not-dispatched"
    assert not calls


@pytest.mark.parametrize("rows", [
    [], [LOCAL], [REMOTE, REMOTE], [REMOTE, {**REMOTE, "status": "local-inbox"}],
    [{**REMOTE, "actor": SELF}], [{**REMOTE, "targetKind": "agent"}],
    [{**REMOTE, "status": "online"}], [{**REMOTE, "deliverable": False}],
    [{**REMOTE, "orgs": []}], [{**REMOTE, "orgs": [" "]}],
    [{key: value for key, value in REMOTE.items() if key != "orgs"}],
    [{**REMOTE, "orgs": "group-shared"}], None, TimeoutError("directory unavailable"),
])
def test_refuses_missing_stale_or_ambiguous_user_before_the_write(rows):
    calls = []
    server = _server([])

    def request(name, params, **kwargs):
        calls.append((name, params))
        if isinstance(rows, Exception):
            raise rows
        return {"targets": rows}

    server._binding = replace(server._binding, request_once=request)
    refused = server._invoke("message.send", "test", time.monotonic(), {**BODY, "to": [PEER]}, None)
    assert (refused.code, refused.dispatch) == ("TARGET_UNRESOLVED", "not-dispatched")
    assert calls == [("targets", {"kind": "user"})]


@pytest.mark.parametrize("absent", [True, False])
def test_unavailable_directory_never_dispatches_a_read_or_send(absent):
    calls = []
    server = _server(calls)
    routes = dict(server._view.routes)
    if absent:
        del routes["targets"]
    else:
        routes["targets"] = replace(routes["targets"], state="not-ready", callable=False)
    server._view = replace(server._view, routes=routes)
    refused = server._invoke("message.send", "test", time.monotonic(), {**BODY, "to": [PEER]}, None)
    assert (refused.code, refused.dispatch) == ("TARGET_UNRESOLVED", "not-dispatched")
    assert not calls


@pytest.mark.parametrize(("case", "elapsed"), [
    ("rebind", 3), ("expired", 90), ("within-budget", 3), ("within-budget", 19.719),
])
def test_directory_read_and_send_share_the_admitted_binding_and_deadline(monkeypatch, case, elapsed):
    server = _server([])
    start = float(int(time.monotonic()) + 1)
    clock = SimpleNamespace(now=start)
    monkeypatch.setattr(carrier, "time", SimpleNamespace(monotonic=lambda: clock.now))
    calls = []

    def request(name, params, *, timeout, **kwargs):
        calls.append((name, timeout))
        if name == "targets":
            if case == "rebind":
                server._binding = replace(server._binding, admit_after=start + 1)
            clock.now += elapsed
            return {"targets": [LOCAL, REMOTE]}
        return _receipt(params)

    server._binding = replace(server._binding, request_once=request)
    response = server._invoke("message.send", "test", start, {**BODY, "to": [PEER]}, None)
    if case == "within-budget":
        assert response.status == 200
        assert calls == [("targets", 90), ("message.send", pytest.approx(90 - elapsed))]
    else:
        assert response.code == ("HTTP_TIMEOUT" if case == "expired" else "DAEMON_UNAVAILABLE")
        assert response.dispatch == "not-dispatched"
        assert calls == [("targets", 90)]
