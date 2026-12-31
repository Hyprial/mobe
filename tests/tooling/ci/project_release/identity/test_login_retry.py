"""The release adapter needs both browser exits and an independently observed token exchange."""

from http.client import HTTPSConnection
from io import StringIO
import json
from pathlib import Path
import ssl
from urllib.parse import urlencode, urlsplit

import pytest

from scripts.ci.project_release import catalog

ROOT = Path(__file__).resolve().parents[5]


def test_registration_is_scoped_to_login_recovery_and_browser_exit():
    cases = catalog.load("3176")
    registered = {case.code for case in cases if case.test == "contract/e2e/product/login_retry.py"}
    assert registered == {"F02.03", "F02.06"}


@pytest.fixture
def adapter(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "contract/e2e/product"))
    import login_retry
    return login_retry


@pytest.fixture
def proof():
    return {
        "opened": True, "exit": True, "retired": True, "renewed": True, "welcomeRetry": True,
        "staleIgnored": True, "offlinePending": True, "assistant": True, "identity": True,
    }


@pytest.fixture
def issuer():
    return {
        "attempts": 2, "grants": ["current"], "denied": True, "lateApproval": True,
        "pendingAfterLate": True, "interrupted": True, "resumed": True,
    }


def test_positive_evidence(adapter, proof, issuer):
    assert adapter.verdict("recover", proof, issuer) == dict.fromkeys(adapter.CHECKS, "PASS")
    for mode in ("close", "deny"):
        assert adapter.verdict(mode, proof, issuer) == dict.fromkeys(adapter.CHECKS, "PASS")


@pytest.mark.parametrize("field", [
    "opened", "exit", "retired", "renewed", "staleIgnored", "offlinePending", "assistant", "identity",
])
def test_cannot_omit_a_recovery_witness(adapter, proof, issuer, field):
    del proof[field]
    assert "FAIL" in adapter.verdict("recover", proof, issuer).values()


@pytest.mark.parametrize("field,value", [
    ("attempts", 1), ("grants", []), ("grants", ["old"]), ("grants", ["old", "current"]),
    ("grants", ["current", "current"]), ("lateApproval", False), ("pendingAfterLate", False),
    ("interrupted", False), ("resumed", False),
])
def test_old_or_missing_exchange_cannot_pass(adapter, proof, issuer, field, value):
    issuer[field] = value
    assert "FAIL" in adapter.verdict("recover", proof, issuer).values()


def test_closed_window_does_not_prove_denial(adapter, proof, issuer):
    issuer["denied"] = False
    assert adapter.verdict("close", proof, issuer)["action"] == "PASS"
    assert adapter.verdict("deny", proof, issuer)["action"] == "FAIL"


@pytest.mark.parametrize("mode", ["deny", "close"])
def test_direct_login_retry_does_not_prove_welcome_entry(adapter, proof, issuer, mode):
    del proof["welcomeRetry"]
    assert adapter.verdict(mode, proof, issuer)["recovery"] == "FAIL"


def test_account_session_does_not_mask_missing_assistant(adapter, proof, issuer):
    proof.update(landingTimeout=True, authenticated=True, expectedOwner=True)
    assert adapter.verdict("recover", proof, issuer)["outcome"] == "FAIL"


def test_one_success_does_not_erase_other_exit_failure(adapter):
    rows = {"deny": dict.fromkeys(adapter.CHECKS, "PASS"), "close": dict.fromkeys(adapter.CHECKS, "BLOCKED")}
    rows["close"]["action"] = "FAIL"
    assert adapter.combine(rows, ("deny", "close")) == {
        "action": "FAIL", "recovery": "BLOCKED", "outcome": "BLOCKED",
    }


def test_exceptions_are_redacted(adapter, monkeypatch, capsys):
    def broken(mode):
        raise RuntimeError("private-grant-value")

    monkeypatch.setattr(adapter, "exercise", broken)
    result = adapter.run_cases({"F02.03": list(adapter.CHECKS)})
    assert result == {"F02.03": dict.fromkeys(adapter.CHECKS, "BLOCKED")}
    captured = capsys.readouterr()
    assert "private-grant-value" not in captured.out + captured.err + json.dumps(result)


@pytest.fixture
def device_lab(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "contract/e2e"))
    monkeypatch.syspath_prepend(str(ROOT / "contract/e2e/product"))
    from _login_issuer import LoginIssuer, VerificationPage
    from _signin_stand_in import CLIENT_ID, DEVICE_GRANT, Server, write_certificates

    ca, cert, key = write_certificates(tmp_path)
    context = ssl.create_default_context(cafile=str(ca))
    service = LoginIssuer("recover")
    log = StringIO()
    server = Server(service, cert, key, log)
    server.RequestHandlerClass = VerificationPage
    origin = urlsplit(service.origin)

    def call(path, data=None, cookie=None, *, form=False):
        conn = HTTPSConnection(origin.hostname, origin.port, context=context, timeout=5)
        headers = {"Origin": service.origin}
        if cookie:
            headers["Cookie"] = cookie
        body = None if data is None else (urlencode(data) if form else json.dumps(data))
        try:
            conn.request("GET" if data is None else "POST", path, body=body, headers=headers)
            response = conn.getresponse()
            value = response.read()
            if response.headers.get_content_type() == "text/html":
                return value.decode()
            if path == "/test/session":
                return response.headers["Set-Cookie"].split(";")[0]
            return json.loads(value)
        finally:
            conn.close()

    def start():
        device = call("/api/auth/device/code", {"client_id": CLIENT_ID}, form=True)
        html = call("/device?" + urlencode({"user_code": device["user_code"]}))
        assert device["user_code"] in html and "取消登录" in html and "确认登录" in html
        return device

    def approve(device):
        code = {"userCode": device["user_code"]}
        cookie = call("/test/session", code)
        assert call("/api/auth/device/approve", code, cookie)["success"] is True

    def poll(device):
        return call("/api/auth/oauth2/token", {
            "client_id": CLIENT_ID, "grant_type": DEVICE_GRANT, "device_code": device["device_code"],
        }, form=True)

    with server:
        yield service, start, call, approve, poll
    for private in (*service.access, *service.refresh, *service.sessions, *service.devices):
        assert private not in log.getvalue()


def test_approval_consumes_only_the_new_grant_after_a_real_disconnect(device_lab):
    service, start, call, approve, poll = device_lab
    old, current = start(), start()
    approve(old)
    assert poll(current)["error"] == "authorization_pending"
    assert call("/test/events")["pendingAfterLate"] is True
    approve(current)
    with pytest.raises(ConnectionError):
        poll(current)
    assert service.witness["grants"] == [] and call("/test/events")["interrupted"] is True
    assert call("/test/restore", {})["success"] is True
    assert "access_token" in poll(current)
    assert poll(current)["error"] == "invalid_grant"
    assert service.witness["grants"] == ["current"]
    assert "access_token" in poll(old)
    assert service.witness["grants"] == ["current", "old"]


def test_browser_denial_is_terminal_and_does_not_grant(device_lab):
    service, start, call, _, poll = device_lab
    first = start()
    code = {"userCode": first["user_code"]}
    assert call("/test/deny", code)["success"] is True
    assert poll(first)["error"] == "access_denied"
    assert call("/api/auth/device/approve", code, call("/test/session", code))["error"] == "access_denied"
    assert service.witness["denied"] and not service.witness["grants"]
