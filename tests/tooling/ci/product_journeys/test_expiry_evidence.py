"""F20.06 only accepts deliberate rejection of the original service with independent withdrawal evidence."""
from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def expiry(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4] / "contract/e2e/product"))
    return importlib.import_module("expiry_grant")


def samples():
    return {
        "cross": {"started": -4, "arrivals": [-3.9], "release": 0.76, "end": 0.8},
        "new": {"started": 0.41, "end": 0.6},
        "later": {"started": 5.6, "end": 5.8},
    }


@pytest.mark.parametrize("target", ["cross", "new", "later"])
@pytest.mark.parametrize(("code", "rejected", "verdict"), [
    (404, True, "PASS"), (404, False, "BLOCKED"), (0, False, "BLOCKED"),
    (401, False, "BLOCKED"), (403, False, "BLOCKED"), (429, False, "BLOCKED"),
    (500, False, "BLOCKED"), (502, False, "BLOCKED"), (503, False, "BLOCKED"),
    (503, True, "BLOCKED"), (200, False, "FAIL"),
])
def test_deadline_is_not_satisfied_by_generic_errors(expiry, target, code, rejected, verdict):
    rows = samples()
    for item in rows.values():
        item.update(code=404, answered=False, rejected=True)
    rows[target].update(code=code, rejected=rejected)
    assert expiry.deadline_result(rows, withdrawn=True) == verdict
    assert expiry.deadline_result(rows, withdrawn=False) == ("FAIL" if verdict == "FAIL" else "BLOCKED")


@pytest.mark.parametrize(("key", "field", "value", "verdict"), [
    ("new", "arrivals", [0.5], "FAIL"),
    ("later", "arrivals", [5.62], "FAIL"),
    ("cross", "started", -1, "BLOCKED"),
    ("cross", "arrivals", [0.1], "BLOCKED"),
    ("cross", "release", 0.5, "BLOCKED"),
    ("new", "started", 4, "BLOCKED"),
    ("later", "started", 4, "BLOCKED"),
    ("new", "answered", True, "FAIL"),
])
def test_deadline_requires_controlled_order(expiry, key, field, value, verdict):
    rows = samples()
    for item in rows.values():
        item.update(code=404, answered=False, rejected=True)
    rows[key][field] = value
    assert expiry.deadline_result(rows, withdrawn=True) == verdict


@pytest.mark.parametrize("target", range(4))
@pytest.mark.parametrize(("reply", "verdict"), [
    ((404, False, True), "PASS"), ((404, False, False), "BLOCKED"),
    ((200, True, False), "FAIL"), ((404, True, True), "FAIL"),
    ((502, False, False), "BLOCKED"), ((503, False, False), "BLOCKED"),
    ((0, False, False), "BLOCKED"), ((403, False, True), "BLOCKED"),
])
def test_disabled_service_rechecks_every_probe(expiry, target, reply, verdict):
    calls = [(404, False, True)] * 4
    calls[target] = reply
    assert expiry.refusal_result(calls, withdrawn=True) == verdict
    assert expiry.refusal_result(calls, withdrawn=False) == ("FAIL" if verdict == "FAIL" else "BLOCKED")


@pytest.mark.parametrize("disabled", [False, True])
@pytest.mark.parametrize("fault", [
    None, "wrong-id", "wrong-port", "wrong-org", "wrong-author", "wrong-time", "still-granted",
    "not-revoked", "provider", "missing-event", "restored", "effective", "duplicate", "exposed",
])
def test_withdrawal_is_bound_to_original_grant(expiry, monkeypatch, fault, disabled):
    ref = expiry.Grant("ref", "provider", "provider/demo", 7777, None if disabled else 1234)
    record = {
        "grantId": "ref", "org": expiry.ORG, "grantor": "author", "service": {"port": 7777}, "effective": False,
        "revokedAtMs": 1234 if disabled else None, "expiresAtMs": ref.expires,
    }
    record.update({
        "wrong-id": {"grantId": "other"}, "wrong-port": {"service": {"port": 7778}},
        "wrong-org": {"org": "wrong"}, "wrong-author": {"grantor": "other"},
        "wrong-time": {"expiresAtMs": 1245}, "still-granted": {"effective": True},
        "not-revoked": {"revokedAtMs": None},
    }.get(fault, {}))

    def command(*args):
        if args[2] == "exposures":
            return {"exposures": [{"port": 7777}] if fault == "exposed" else []}
        assert "--include-revoked" in args and str(ref.port) in args
        return {"granted": [record] * (2 if fault == "duplicate" else 1)}

    def events(daemon, org, owner, grant_id):
        assert (org, owner, grant_id) == (expiry.ORG, "author", "ref")
        if fault == "missing-event":
            return ["ready"]
        return ["ready", "removed"] + (["ready"] if fault == "restored" else [])

    monkeypatch.setattr(expiry, "gateway_states", events)
    bob = SimpleNamespace(providers=lambda token: {"provider": {}} if fault == "provider" else {})
    lab = SimpleNamespace(
        a=SimpleNamespace(command=command), b=object(), devices={"a": SimpleNamespace(owner="author")},
        model_branch=SimpleNamespace(magpies={"b": bob}, token="controlled"),
        _received=lambda daemon, gid: {"effective": True} if fault == "effective" else None,
    )
    expected = fault is None or (not disabled and fault in {"exposed", "not-revoked"})
    assert expiry.withdrawn(lab, ref, disabled=disabled) is expected


@pytest.mark.parametrize(("status", "error", "ok"), [
    (404, {"type": "not_found_error", "message": "model 'provider/demo' unavailable"}, True),
    (404, {"type": "not_found_error", "message": "model 'provider/demo2' unavailable"}, False),
    (404, {"type": "not_found_error", "message": "model 'extra/provider/demo' unavailable"}, False),
    (404, {"type": "not_found_error", "message": "gateway not found"}, False),
    (404, {"type": "bad_request", "message": "provider/demo"}, False),
    (404, None, False),
    (503, {"type": "not_found_error", "message": "provider/demo"}, False),
])
def test_explicit_rejection_identifies_missing_model(expiry, status, error, ok):
    assert expiry.missing_model("provider/demo", status, error) is ok


@pytest.mark.parametrize(("status", "payload", "reply", "verified"), [
    (200, {"choices": [{"message": {"content": "e2e-033:ping"}}]}, "e2e-033:ping", False),
    (404, {"error": {"type": "not_found_error", "message": "model provider/demo unavailable"}}, None, True),
    (404, {"error": {"type": "not_found_error", "message": "model other/demo unavailable"}}, None, False),
    (404, {}, None, False),
    (503, {"error": {"type": "not_found_error", "message": "model provider/demo unavailable"}}, None, False),
    (0, {}, None, False),
])
def test_wire_response_is_checked_and_ordinary_chat_keeps_its_interface(expiry, monkeypatch, status, payload, reply, verified):
    fixture = importlib.import_module("_model_gateway_fixture")
    checks = []
    client = object.__new__(fixture.IsolatedMagpie)
    client.port = 1234
    monkeypatch.setattr(client, "require_safe", lambda: checks.append("ready"))

    def request(port, method, path, body, timeout):
        assert checks.pop() == "ready"
        assert (port, method, path) == (1234, "POST", "/v1/chat/completions")
        assert body["model"] == "provider/demo" and body["messages"][0]["content"] == "ping"
        if not status:
            raise TimeoutError
        return status, json.dumps(payload).encode()

    monkeypatch.setattr(fixture, "_request", request)
    assert client.chat("provider/demo", "ping") == (status, reply)
    assert expiry.answered(client, "provider/demo", "ping") == (status, reply is not None, verified)
