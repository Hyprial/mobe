"""Pin the unbound read and the refusal of remote connector management."""

from tests.support.golden.app import golden_daemon as golden_daemon


def test_connector_golden(golden_daemon, monkeypatch):
    daemon = golden_daemon()
    monkeypatch.setattr(daemon.app, "_bound_grantor", lambda _: ("example", "operator", 1))
    golden = daemon.golden("request_methods", "agent-connector")
    member = {"name": "alpha"}
    proposal = {
        **member,
        "operation": "setup",
        "host": {
            "host": "example", "subject": "alpha", "context": "primary", "execution": "run",
            "protocol": "mobe.external.v1", "authorization": "1",
            "capabilities": ["accept", "call", "invalidate", "lookup", "route", "untrusted-content"],
        },
    }
    revoke = {**member, "operation": "release", "version": "a" * 32}
    for method, params in [("prepare", proposal), ("status", member), ("release", revoke)]:
        refusal = golden.call(f"agent.connector.{method}", params, origin=None, label="no-local-operator")
        assert refusal.code == "LOCAL_OPERATOR_REQUIRED"
    assert golden.call("agent.connector.status", member)["state"] == "unbound"
    lookup = golden.call("agent.connector.status", {**member, "operation": "setup"}, label="not-submitted")
    assert lookup["state"] == "unknown"
    release = {"publisher": "publisher", "package": "sample", "version": "1", "digest": "a" * 64}
    installation = {
        "statement": {
            "purpose": "mobe.external.installation.v1", "protocol": "mobe.external.v1",
            "signer": "unapproved", "keyId": "unknown", "host": "test-instance",
            "hostRelease": release, "pluginRelease": release,
            "publicKey": "A" * 43 + "=", "issuer": "example", "account": "operator",
            "device": "test", "sequence": 1, "issuedAtMs": 1, "expiresAtMs": 2, "state": "active",
        },
        "signature": "A" * 86 + "==",
    }
    for action, params in [("installation", installation), ("assignment", revoke)]:
        method = "agent.connector." + action
        assert golden.call(method, params, origin=None, label="no-local-operator").code == "LOCAL_OPERATOR_REQUIRED"
        assert golden.call(method, params, label="not-approved").code == "CALLER_NOT_AUTHORIZED"
    golden.check()
