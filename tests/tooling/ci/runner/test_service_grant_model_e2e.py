from __future__ import annotations

import http.client
import importlib
import json
import os
import runpy
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.configuration.network_profile import NetworkProfile

ROOT = Path(__file__).resolve().parents[4]
RUNNER = ROOT / "contract/e2e/run-service-grant.py"
ISSUER = "https://staging.example.test"
CLIENT = "public-test-client"
ADMIN = "management-key-for-e2e-033-model-tests"
GRANT = "sg." + "a" * 26
GRANTOR = "mobe:alice-fixture"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(RUNNER.parent))
    return runpy.run_path(str(RUNNER))


@pytest.fixture
def scenario(runner, tmp_path):
    profile = NetworkProfile(org="fixture", issuer=ISSUER, client_id=CLIENT)
    return runner["Scenario"](tmp_path, Path("mobe"), "/fixture/sidecar", {}, profile, "/fixture/magpie", None)


def fake_binary(tmp_path: Path) -> str:
    binary = tmp_path / "fake-magpie"
    binary.write_text('#!/bin/sh\necho "ran $*"\n')
    binary.chmod(0o700)
    return str(binary)


def test_guard_pins_the_role_and_passes_only_gateway_key(runner, tmp_path):
    fixture = importlib.import_module("_model_gateway_fixture")
    env = {"PATH": "/usr/bin:/bin", "XDG_CONFIG_HOME": str(tmp_path / "config")}
    fixture.guard_role(env, tmp_path, fake_binary(tmp_path), 45678)
    assert json.loads((tmp_path / "config/magpie/settings.json").read_text()) == {"noStats": True}
    assert env["MAGPIE_ADDR"] == "127.0.0.1:45678"
    assert (env["MAGPIE_NO_STATS"], env["MAGPIE_NO_ACCOUNTS"], env["MAGPIE_NO_HANDOVER"]) == ("1", "1", "1")
    assert env["PATH"].split(os.pathsep)[0] == str(tmp_path / "magpie-guard")
    passed = subprocess.run(["magpie", "gateway-key", "add", "x"], env=env, capture_output=True, text=True)
    assert (passed.returncode, passed.stdout) == (0, "ran gateway-key add x\n")
    for args in (["daemon", "status"], ["daemon", "install", "--no-web"], ["daemon", "start"], ["serve"], []):
        refused = subprocess.run(["magpie", *args], env=env, capture_output=True, text=True)
        assert refused.returncode == fixture.GUARD_EXIT
        assert "ran" not in refused.stdout


def test_magpie_prerequisite_comes_only_from_the_named_variable(runner, tmp_path, monkeypatch):
    monkeypatch.delenv("MOBE_E2E_MAGPIE", raising=False)
    assert runner["_magpie"]() == (None, "missing executable: MOBE_E2E_MAGPIE")
    (tmp_path / "plain").write_text("")
    monkeypatch.setenv("MOBE_E2E_MAGPIE", str(tmp_path / "plain"))
    assert runner["_magpie"]() == (None, "missing executable: MOBE_E2E_MAGPIE")
    monkeypatch.setenv("MOBE_E2E_MAGPIE", fake_binary(tmp_path))
    assert runner["_magpie"]() == (str(tmp_path / "fake-magpie"), None)


def test_missing_magpie_blocks_only_the_model_phases(runner, tmp_path):
    profile = NetworkProfile(org="fixture", issuer=ISSUER, client_id=CLIENT)
    reason = "missing executable: MOBE_E2E_MAGPIE"
    scenario = runner["Scenario"](tmp_path, Path("mobe"), "/fixture/sidecar", {}, profile, None, reason)
    scenario.space_id = "space"
    scenario.recipients_ready = True
    scenario.remote_port = 20000
    scenario.direct_grant_id = GRANT
    for name in ("org", "expose", "grant", "recipient", "echo", "renew", "revoke", "members", "unexpose", "restart"):
        setattr(scenario, f"phase_{name}", lambda: {})
    scenario.execute()
    statuses = {row["step"]: row["status"] for row in scenario.results}
    general = [step for step in statuses if int(step[:2]) <= 10]
    model = [step for step in statuses if int(step[:2]) > 10]
    assert len(general) == 10 and all(statuses[step] == "PASS" for step in general)
    assert len(model) == 7 and all(statuses[step] == "BLOCKED" for step in model)
    assert scenario.results[10]["missingPrerequisites"] == ["magpie"]
    assert scenario.evidence["modelBranch"] == {"magpieUnderTest": "unavailable", "blocked": reason}


class FakeMagpie:
    """Stands in for one isolated gateway: Alice's chat goes to the real synthetic upstream."""

    def __init__(self, binary: str, env: dict[str, str], log: Path) -> None:
        self.port = 1
        self.url = ""
        self.key = ""

    def start(self) -> dict[str, object]:
        return {"version": "0.0.0", "receiptMatchesPinnedAddress": True}

    def cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        values = dict(arg.split("=", 1) for arg in args if "=" in arg)
        self.url, self.key = values["url"], values["key"]
        return subprocess.CompletedProcess(args, 0, "", "")

    def models(self) -> list[str]:
        return ["synthetic/e2e-model"]

    def chat(self, model: str, prompt: str, timeout: float = 30) -> tuple[int, str | None]:
        host, port = self.url.removeprefix("http://").split("/", 1)[0].split(":")
        connection = http.client.HTTPConnection(host, int(port), timeout=timeout)
        body = json.dumps({"model": "e2e-model", "messages": [{"role": "user", "content": prompt}]})
        connection.request("POST", "/v1/chat/completions", body, {"Authorization": f"Bearer {self.key}"})
        response = connection.getresponse()
        data = json.loads(response.read())
        connection.close()
        return response.status, data["choices"][0]["message"]["content"]


def test_gateway_phase_protects_the_upstream_key(runner, scenario, tmp_path, monkeypatch):
    model = importlib.import_module("_service_grant_model")
    monkeypatch.setattr(model, "IsolatedMagpie", FakeMagpie)
    monkeypatch.setattr(model, "magpie_version", lambda binary, env: "0.0.0")
    monkeypatch.setattr(model, "proxy_v2_answer", lambda port: "400")
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(tmp_path / "artifacts"))
    branch = scenario.model_branch
    try:
        scenario._run_phase("11-model-gateways-and-upstream", branch.phase_gateways)
    finally:
        branch.close()
    row = scenario.results[0]
    assert row["status"] == "PASS"
    assert row["proxyV2AnswerFromAliceMagpie"] == "400"
    assert branch.ready("modelGateways") is True
    key = branch.upstream.key
    assert key in scenario.protected
    published = runner["_publish"]({"steps": scenario.results, **scenario.evidence}, scenario.protected)
    assert key not in published.read_text()
    with pytest.raises(AssertionError, match="protected value"):
        runner["_publish"]({"leak": key}, scenario.protected)


def prepare_recipient(scenario, provider: dict[str, object], *, ledger_mode: int = 0o600) -> str:
    fixture = importlib.import_module("_model_gateway_fixture")
    branch = scenario.model_branch
    branch.grant_id = GRANT
    scenario.devices["a"] = SimpleNamespace(owner=GRANTOR)
    ident = fixture.provider_id("group-demo", GRANTOR, GRANT)
    state = scenario.b.root / "state"
    (state / "model-provider").mkdir(parents=True)
    (state / "model-provider/admin.json").write_text(json.dumps({"phase": "active", "name": "n", "secret": ADMIN}))
    (state / "logs").mkdir()
    event = {"event": "service.grant.gateway.state", "org": "group-demo", "grantor": GRANTOR, "grantId": GRANT, "state": "ready"}
    (state / "logs/daemon.jsonl").write_text(json.dumps(event) + "\n")
    ledger = state / "service-grants/gateway-ledger.json"
    ledger.parent.mkdir()
    ledger.write_text(json.dumps({"version": 1, "owned": [["group-demo", GRANTOR, GRANT]]}))
    ledger.chmod(ledger_mode)
    rows = {ident: {"id": ident, "name": ident, **provider}}
    branch.magpies["b"] = SimpleNamespace(
        models=lambda: [f"{ident}/synthetic/e2e-model"],
        providers=lambda token: rows if token == ADMIN else {},
    )
    return ident


def recipient_phase(scenario, monkeypatch) -> dict[str, object]:
    received = {"effective": True, "keyStored": False, "entryId": None, "service": {"kind": "model-gateway"}}
    monkeypatch.setattr(scenario, "_received", lambda daemon, grant: received if daemon is scenario.b else None)
    monkeypatch.setattr(scenario, "_connect", lambda daemon, name: 30001)
    scenario._run_phase("13-model-recipient-provider", scenario.model_branch.phase_provider)
    return scenario.results[-1]


def test_recipient_phase_accepts_one_key_less_provider_and_protects_the_admin_key(runner, scenario, tmp_path, monkeypatch):
    ident = prepare_recipient(scenario, {"chat": "http://127.0.0.1:30001/v1", "keyList": None, "preset": ""})
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(tmp_path / "artifacts"))
    row = recipient_phase(scenario, monkeypatch)
    assert row["status"] == "PASS", row
    assert row["providerId"] == ident
    assert row["modelId"] == "/synthetic/e2e-model"
    assert row["ledgerMode"] == "0o600"
    assert ADMIN in scenario.protected
    published = runner["_publish"]({"steps": scenario.results}, scenario.protected)
    assert ADMIN not in published.read_text()


@pytest.mark.parametrize(
    ("change", "check"),
    [
        ({"keyList": [{"id": "k"}]}, "noKey"),
        ({"chat": "http://127.0.0.1:30002/v1"}, "chatIsMapping"),
        ({"preset": "openai"}, "noPreset"),
    ],
)
def test_recipient_phase_fails_a_provider_that_is_not_the_grant(scenario, monkeypatch, change, check):
    provider = {"chat": "http://127.0.0.1:30001/v1", "keyList": None, "preset": "", **change}
    prepare_recipient(scenario, provider)
    row = recipient_phase(scenario, monkeypatch)
    assert row["status"] == "FAIL"
    assert row["providerChecks"][check] is False
    assert scenario.model_branch.ready("modelProvider") is False


def test_recipient_phase_fails_a_ledger_others_can_read(scenario, monkeypatch):
    prepare_recipient(scenario, {"chat": "http://127.0.0.1:30001/v1", "keyList": None, "preset": ""}, ledger_mode=0o644)
    row = recipient_phase(scenario, monkeypatch)
    assert (row["status"], row["ledgerMode"]) == ("FAIL", "0o644")
