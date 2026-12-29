"""F02.04 must distinguish local post-login evidence from remote default discovery."""

import json
from pathlib import Path
from urllib.parse import urlencode

import pytest

from scripts.ci.project_release import catalog


ROOT = Path(__file__).resolve().parents[5]


def test_one_home_adapter():
    registered = {case.code for case in catalog.load("3176")
                  if case.test == "contract/e2e/product/login_home/runner.py"}
    assert registered == {"F02.04"}


@pytest.fixture
def adapter(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "contract/e2e"))
    monkeypatch.syspath_prepend(str(ROOT / "contract/e2e/product"))
    from login_home import runner
    return runner


@pytest.fixture
def proof():
    return {
        "known": {"outage": True, "assistant": True, "restored": True},
        "fresh": {"outage": True, "assistant": True, "restored": True, "renewed": True},
    }


@pytest.fixture
def exchange():
    return {"attempts": 3, "grants": ["old", "current"], "expired": True}


def test_local_organizations_cannot_prove_remote_discovery(adapter, proof, exchange):
    assert adapter.verdict(proof, exchange) == {"action": "PASS", "outcome": "BLOCKED", "recovery": "PASS"}


@pytest.mark.parametrize("seat", ["known", "fresh"])
@pytest.mark.parametrize("flag", ["outage", "assistant", "restored"])
def test_partial_browser_results_never_hide_a_confirmed_failure(adapter, proof, exchange, seat, flag):
    proof[seat][flag] = False
    result = adapter.verdict(proof, exchange)
    assert result["action" if flag == "outage" else "outcome"] == "FAIL"
    del proof[seat][flag]
    result = adapter.verdict(proof, exchange)
    assert result["action" if flag == "outage" else "outcome"] == "BLOCKED"


@pytest.mark.parametrize("field,value", [
    ("expired", False), ("attempts", 2), ("grants", ["old", "old"]),
    ("grants", ["old", "current", "current"]), ("grants", ["current"]),
])
def test_wrong_or_missing_exchange_cannot_recover(adapter, proof, exchange, field, value):
    exchange[field] = value
    assert adapter.verdict(proof, exchange)["recovery"] == "FAIL"


def test_expired_approval_cannot_consume_the_grant(adapter):
    from _signin_stand_in import CLIENT_ID, DEVICE_GRANT

    issuer = adapter.HomeIssuer()
    issuer.origin = "https://issuer.example.test"
    headers = {"Origin": issuer.origin}

    def post(path, fields, *, form=False):
        body = urlencode(fields) if form else json.dumps(fields)
        _, status, result, extra = issuer.answer("POST", path, headers, body.encode())
        return status, result, extra

    for attempt in range(3):
        _, device, _ = post("/api/auth/device/code", {"client_id": CLIENT_ID}, form=True)
        code = {"userCode": device["user_code"]}
        _, _, cookies = post("/test/session", code)
        headers["Cookie"] = cookies["Set-Cookie"].split(";")[0]
        assert post("/api/auth/device/approve", code)[0] == 200
        status, result, _ = post("/api/auth/oauth2/token", {
            "client_id": CLIENT_ID, "grant_type": DEVICE_GRANT, "device_code": device["device_code"],
        }, form=True)
        if attempt == 1:
            assert status == 400 and result == {"error": "expired_token"}
        else:
            assert status == 200
            account, _ = issuer.access[result["access_token"]]
            assert account == issuer.accounts[attempt // 2]
    assert issuer.witness["expired"] is True
    assert issuer.witness["grants"] == ["old", "current"]


def test_requires_isolation_before_product_launch(adapter, monkeypatch):
    monkeypatch.delenv("MOBE_NETWORK_ISOLATED", raising=False)
    with pytest.raises(RuntimeError, match="isolated"):
        adapter.exercise()


def test_blocked_launch_preserves_job_binding_and_hides_private_errors(adapter, monkeypatch, capsys, tmp_path):
    path = tmp_path / "result.json"
    envelope = {"sha": "a" * 40, "token": "synthetic-job-key", "batch": "batch"}
    monkeypatch.setenv("MOBE_PRODUCT_REQUEST", json.dumps({**envelope, "cases": {"F02.04": list(adapter.CHECKS)}}))
    monkeypatch.setenv("MOBE_PRODUCT_RESULTS", str(path))

    def unavailable():
        raise RuntimeError("synthetic-private-data")

    monkeypatch.setattr(adapter, "exercise", unavailable)
    adapter.main()
    assert json.loads(path.read_text(encoding="utf-8")) == {
        **envelope, "results": {"F02.04": dict.fromkeys(adapter.CHECKS, "BLOCKED")},
    }
    output = capsys.readouterr()
    for secret in ("synthetic-private-data", envelope["token"]):
        assert secret not in output.out + output.err
    with pytest.raises(FileExistsError):
        adapter.main()
