"""A method's declared call deadline replaces the carrier default, capped at the budget range.

Decision (2026-12-10): request_http takes ``min(timeoutSeconds, 120)`` from the
daemon catalog entry of the called method; a method without a declaration keeps
``budgets.request_timeout`` (15 s by default). The declared value also appears
in the route's public JSON and the HTTP contract document, so a session that
pins the contract digest pins the deadline too.
"""

from types import SimpleNamespace

import pytest

from mobe.gui.request.http_contract import project_catalog
from mobe.gui.request.request_http import server as carrier
from mobe.gui.request.request_http.catalog import CatalogProblem, _validate_entry, declaration_document, http_contract_document
from mobe.gui.request.request_http.server import RequestHttpServer
from mobe.kernel import ipc_errors
from tests.shell.request_http.test_server import _config, _entries, _fake

_JOINED = {"org": "group-test", "spaceId": "space-test",
           "steps": [{"kind": "join-org", "ok": True, "detail": "joined"}]}
_LOGGED_OUT = {"ok": True, "operationId": "operation-0001", "receiptId": "receipt-0001", "state": "completed",
               "loggedOut": True, "removed": [], "issuerRevocation": "revoked", "nextAction": "login"}


def _observe(entries, method):
    handshake, _ = _fake(entries)
    observed = []

    def request(name, params, **kwargs):
        if name != method:
            return handshake(name, params, **kwargs)
        observed.append(kwargs["timeout"])
        if method == "targets":
            return {"targets": []}
        return _LOGGED_OUT if method == "auth.logout" else _JOINED

    return request, observed


def _invoke(tmp_path, monkeypatch, entries, method, params):
    request, observed = _observe(entries, method)
    server = RequestHttpServer(_config(tmp_path), request_once=request)
    server.start()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(carrier, "time", SimpleNamespace(monotonic=lambda: 102.0))
            result = server._invoke(method, "declared-budget", 100.0, params, None)
        return result, observed, server
    finally:
        server.shutdown()


def test_a_declared_deadline_reaches_the_daemon_call(tmp_path, monkeypatch):
    result, observed, server = _invoke(tmp_path, monkeypatch, _entries(), "org.join", {"link": "mobe://join#v3.x"})
    assert result.status == 200, result.payload
    assert observed == [58.0]
    route = server._view.routes["org.join"]
    assert route.public_json()["timeoutSeconds"] == 60
    [method] = [item for item in http_contract_document([route])["methods"]]
    assert method["timeoutSeconds"] == 60
    served = project_catalog(
        {
            "methods": [
                route.public_json(),
                server._view.routes["org.leave"].public_json(),
                server._view.routes["org.list"].public_json(),
            ]
        }
    )
    assert served["paths"]["/daemon/request/org.join"]["post"]["x-mobe-timeout-seconds"] == 60
    assert served["paths"]["/daemon/request/org.leave"]["post"]["x-mobe-timeout-seconds"] == 60
    assert "x-mobe-timeout-seconds" not in served["paths"]["/daemon/request/org.list"]["post"]


@pytest.mark.parametrize("declared,expected", [(1, -1.0), (120, 118.0)])
def test_the_declared_deadline_is_taken_as_declared_within_the_range(tmp_path, monkeypatch, declared, expected):
    entries = _entries()
    for entry in entries:
        if entry["name"] == "org.join":
            entry["timeoutSeconds"] = declared
    monkeypatch.setattr(carrier, "daemon_request_declarations", lambda: [dict(entry) for entry in entries])
    result, observed, _ = _invoke(tmp_path, monkeypatch, entries, "org.join", {"link": "mobe://join#v3.x"})
    if expected < 0:
        assert result.status == 408 and observed == []
    else:
        assert result.status == 200 and observed == [expected]


def test_logout_is_called_with_the_deadline_its_real_declaration_carries(tmp_path, monkeypatch):
    result, observed, server = _invoke(
        tmp_path, monkeypatch, _entries(), "auth.logout", {"confirm": True, "operationKey": "opkey-0123456789abcdef"}
    )
    assert result.status == 200, result.payload
    assert observed == [43.0]
    assert server._view.routes["auth.logout"].public_json()["timeoutSeconds"] == 45


def test_an_undeclared_method_keeps_the_carrier_default_and_its_digest_fields():
    entries = _entries()
    plain = [entry for entry in entries if entry["httpExposed"] and "timeoutSeconds" not in entry]
    assert plain
    document = declaration_document(plain)
    assert all("timeoutSeconds" not in method for method in document["methods"])
    declared = [entry for entry in entries if entry["name"] == "org.join"]
    assert declaration_document(declared)["methods"][0]["timeoutSeconds"] == 60


@pytest.mark.parametrize("seconds,status", [(20.0, 200), (80.0, 200), (95.0, 504)])
def test_a_slow_start_is_answered_and_not_reported_as_unknown(tmp_path, monkeypatch, seconds, status):
    """The daemon answers a start after ``seconds`` on a clock that only the test moves (#610)."""

    entries = _entries()
    handshake, _ = _fake(entries)
    now = [100.0]

    def request(name, params, **kwargs):
        if name != "agent.start":
            return handshake(name, params, **kwargs)
        now[0] += min(seconds, kwargs["timeout"])
        if seconds > kwargs["timeout"]:
            raise ipc_errors.IpcTimeoutError("no answer in time")
        return {"ok": True, "accepted": True, "running": True}

    server = RequestHttpServer(_config(tmp_path), request_once=request)
    server.start()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(carrier, "time", SimpleNamespace(monotonic=lambda: now[0]))
            result = server._invoke("agent.start", "slow-start", 100.0, {"name": "worker"}, None)
    finally:
        server.shutdown()
    assert result.status == status, result.payload
    if status == 200:
        assert result.payload["dispatch"] == "dispatched" and result.payload["result"]["running"] is True
    else:
        assert result.payload["dispatch"] == "unknown"


def test_directory_check_shares_the_declared_timeout(tmp_path, monkeypatch):
    result, observed, server = _invoke(tmp_path, monkeypatch, _entries(), "targets", {"kind": "user"})
    assert result.status == 200 and observed == [43.0]
    assert server._view.routes["targets"].public_json()["timeoutSeconds"] == 45


def test_declared_method_deadlines_match_the_contract():
    declared = {
        method["name"]: method["timeoutSeconds"]
        for method in declaration_document(_entries())["methods"]
        if "timeoutSeconds" in method
    }
    assert declared == {
        "agent.start": 90,
        "auth.logout": 45,
        "message.send": 90,
        "org.join": 60,
        "org.join.confirm": 60,
        "org.join.preview": 60,
        "org.leave": 60,
        "org.request": 60,
        "targets": 45,
    }


@pytest.mark.parametrize("value", [0, 121, 1.5, "60", True, None])
def test_a_daemon_entry_with_an_invalid_deadline_is_refused(value):
    [entry] = [dict(item) for item in _entries() if item["name"] == "org.join"]
    entry["timeoutSeconds"] = value
    with pytest.raises(CatalogProblem, match="timeoutSeconds"):
        _validate_entry(entry)
