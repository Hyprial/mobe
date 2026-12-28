from __future__ import annotations

import contextlib
import http.client
import importlib
import json
import os
import runpy
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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


STAND_IN = """#!{python}
import json, os, sys
from pathlib import Path
config = Path(os.environ["XDG_CONFIG_HOME"]) / "magpie"
if sys.argv[1] == "presets":
    for ident in os.environ.get("STAND_IN_PRESETS", "anthropic deepseek openai openrouter synthetic").split():
        print(f"  {{ident}}  magpie provider add {{ident}} <key>")
    raise SystemExit(int(os.environ.get("STAND_IN_PRESETS_EXIT", "0")))
config.mkdir(parents=True, exist_ok=True)
(config / "added").write_text(" ".join(sys.argv[3:4]))
pairs = dict(arg.split("=", 1) for arg in sys.argv[4:])
row = {{"id": sys.argv[3], "name": sys.argv[3], "chat": pairs["url"], **json.loads(os.environ.get("STAND_IN_ROW", "{{}}"))}}
(config / "providers.json").write_text(os.environ.get("STAND_IN_FILE") or json.dumps({{"providers": [row]}}))
"""


def stand_in(tmp_path: Path, **behaviour: str):
    fixture = importlib.import_module("_model_gateway_fixture")
    binary = tmp_path / "stand-in-magpie"
    binary.write_text(STAND_IN.format(python=sys.executable))
    binary.chmod(0o700)
    env = {"XDG_CONFIG_HOME": str(tmp_path / "config"), "MAGPIE_ADDR": "127.0.0.1:1", **behaviour}
    return fixture, fixture.IsolatedMagpie(str(binary), env, tmp_path / "log", proxy=False)


def test_the_written_provider_is_no_preset_and_only_loopback(runner, tmp_path):
    fixture, magpie = stand_in(tmp_path)
    fixture.add_local_provider(magpie, "http://127.0.0.1:2/v1", "k")
    assert (tmp_path / "config/magpie/added").read_text() == fixture.UPSTREAM


@pytest.mark.parametrize("behaviour", [
    {"STAND_IN_PRESETS": "anthropic deepseek openai openrouter synthetic mobe-e2e-local"},
    {"STAND_IN_PRESETS": "anthropic deepseek openai openrouter"},
    {"STAND_IN_PRESETS": "deepseek"},
    {"STAND_IN_PRESETS": ""},
    {"STAND_IN_PRESETS_EXIT": "1"},
])
def test_a_preset_name_or_unreadable_list_stops_before_the_add(runner, tmp_path, behaviour):
    fixture, magpie = stand_in(tmp_path, **behaviour)
    with pytest.raises(fixture.UnsafeProvider):
        fixture.add_local_provider(magpie, "http://127.0.0.1:2/v1", "k")
    assert not (tmp_path / "config/magpie/added").exists()


@pytest.mark.parametrize("behaviour", [
    {"STAND_IN_ROW": '{"anthropic": "https://api.synthetic.new/anthropic"}'},
    {"STAND_IN_ROW": '{"decide": "api.example.test/v1"}'},
    {"STAND_IN_ROW": '{"modelsURL": "http://10.0.0.1/v1/models"}'},
    {"STAND_IN_ROW": '{"chat": "http://127.0.0.1@example.test/v1"}'},
    {"STAND_IN_ROW": '{"proxy": "example.test:8080"}'},
    {"STAND_IN_ROW": '{"preset": "synthetic"}'},
    {"STAND_IN_ROW": '{"chat": ""}'},
    {"STAND_IN_ROW": '{"id": "another"}'},
    {"STAND_IN_FILE": "not json"},
    {"STAND_IN_FILE": '{"providers": []}'},
    {"STAND_IN_FILE": json.dumps({"providers": [{"id": "mobe-e2e-local", "chat": "http://127.0.0.1:2/v1"}] * 2})},
    {"STAND_IN_ROW": '{"chat": "http://127.0.0.1:3/v1"}'},
])
def test_a_stored_provider_that_could_send_outside_is_refused(runner, tmp_path, behaviour):
    fixture, magpie = stand_in(tmp_path, **behaviour)
    with pytest.raises(fixture.UnsafeProvider):
        fixture.add_local_provider(magpie, "http://127.0.0.1:2/v1", "k")


def test_every_loopback_spelling_and_a_named_host_pass(runner, tmp_path):
    fixture = importlib.import_module("_model_gateway_fixture")
    (tmp_path / "magpie").mkdir()
    rows = [
        {"id": "a", "chat": "http://127.0.0.1:1/v1", "anthropic": "http://[::1]:1", "gemini": "http://localhost:1",
         "website": "https://example.test"},
        {"id": "b", "chat": "https://api.example.test/v1"},
    ]
    (tmp_path / "magpie/providers.json").write_text(json.dumps({"providers": rows}))
    ports, hosts = {"a": 1, "b": None}, {"b": ("api.example.test",)}
    fixture.require_local_providers(tmp_path, frozenset(), ports, allowed_hosts=hosts)
    for refused in ({"ports": ports}, {"ports": {"a": 2, "b": None}, "allowed_hosts": hosts}):
        with pytest.raises(fixture.UnsafeProvider):
            fixture.require_local_providers(tmp_path, frozenset(), **refused)


def test_magpie_processes_get_a_refusing_proxy_that_notes_hosts(runner, tmp_path):
    fixture = importlib.import_module("_model_gateway_fixture")
    env = {"MAGPIE_ADDR": "127.0.0.1:1"}
    magpie = fixture.IsolatedMagpie(fake_binary(tmp_path), env, tmp_path / "log")
    try:
        assert "HTTP_PROXY" not in env and magpie.env["NO_PROXY"] == "127.0.0.1,localhost,::1"
        port = int(magpie.env["HTTPS_PROXY"].rsplit(":", 1)[1])
        for host in ("models.dev", "api.synthetic.new"):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            connection.request("CONNECT", f"{host}:443")
            assert connection.getresponse().status == 403
            connection.close()
        assert magpie.unexpected_hosts() == ["api.synthetic.new"]
    finally:
        magpie.stop()


@pytest.fixture
def gateway(runner, tmp_path):
    """A loopback server standing where a Magpie listens; it keeps every prompt it is sent."""

    posts: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            return None

        def do_POST(self) -> None:
            posts.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(port=server.server_address[1], posts=posts)
    server.shutdown()
    server.server_close()


def guarded(root: Path, port: int, rows: list[dict[str, object]], *, proxy: bool = False):
    """A real IsolatedMagpie over ``rows``, expecting the provider "p" on loopback port 7."""

    root.mkdir(exist_ok=True)
    fixture, stand = stand_in(root)
    magpie = fixture.IsolatedMagpie(
        stand.binary, {**stand.env, "MAGPIE_ADDR": f"127.0.0.1:{port}"}, root / "log", proxy=proxy,
    )
    store(root, rows)
    magpie.expect("p", 7)
    return fixture, magpie


def store(root: Path, rows: list[dict[str, object]]) -> None:
    (root / "config/magpie").mkdir(parents=True, exist_ok=True)
    (root / "config/magpie/providers.json").write_text(json.dumps({"providers": rows}))


LOCAL = {"id": "p", "chat": "http://127.0.0.1:7/v1"}
OUTSIDE = {"id": "p", "chat": "https://api.example.test/v1"}


@pytest.mark.parametrize("rows", [
    [OUTSIDE], [{**LOCAL, "anthropic": "https://api.example.test"}], [{"id": "p", "chat": "http://127.0.0.1:8/v1"}],
    [LOCAL, LOCAL], [LOCAL, {"id": "q", "chat": "http://127.0.0.1:7/v1"}], [{**LOCAL, "proxy": "example.test:1"}],
])
def test_neither_send_issues_a_request_when_the_stored_provider_is_wrong(gateway, tmp_path, rows):
    fixture, magpie = guarded(tmp_path / "bob", gateway.port, rows)
    with pytest.raises(fixture.UnsafeProvider):
        magpie.chat("p/m", "prompt")
    with pytest.raises(fixture.UnsafeProvider):
        fixture.StreamWatch(magpie, "p/m", "prompt")
    assert gateway.posts == []


def test_a_local_provider_is_checked_before_every_send(gateway, tmp_path):
    fixture, magpie = guarded(tmp_path / "bob", gateway.port, [LOCAL])
    magpie.chat("p/m", "one")
    fixture.StreamWatch(magpie, "p/m", "two").join(10)
    getattr(magpie, "allow_absent", lambda name: None)("p")
    store(tmp_path / "bob", [])
    magpie.chat("p/m", "withdrawn")
    assert len(gateway.posts) == 3
    store(tmp_path / "bob", [OUTSIDE])
    with pytest.raises(fixture.UnsafeProvider):
        magpie.chat("p/m", "three")
    store(tmp_path / "bob", [LOCAL])
    with pytest.raises(fixture.UnsafeProvider):
        magpie.chat("p/m", "after the file was put back")
    assert len(gateway.posts) == 3


def test_the_hop_behind_and_the_proxy_record_also_stop_a_send(gateway, tmp_path):
    fixture, bob = guarded(tmp_path / "bob", gateway.port, [LOCAL])
    _, bob.behind = guarded(tmp_path / "alice", gateway.port, [OUTSIDE])
    with pytest.raises(fixture.UnsafeProvider):
        bob.chat("p/m", "prompt")
    _, noted = guarded(tmp_path / "noted", gateway.port, [LOCAL], proxy=True)
    try:
        noted.proxy.hosts.add("api.example.test")
        with pytest.raises(fixture.UnsafeProvider):
            noted.chat("p/m", "prompt")
    finally:
        noted.stop()
    assert gateway.posts == []


def test_after_one_refused_send_a_later_phase_sends_nothing(scenario, gateway, tmp_path):
    _, magpie = guarded(tmp_path / "bob", gateway.port, [OUTSIDE])
    branch = scenario.model_branch
    branch.magpies["b"], branch.model, branch.upstream = magpie, "p/m", SimpleNamespace(calls=[])
    scenario.devices["a"] = SimpleNamespace(owner=GRANTOR)
    scenario._run_phase("14-model-turn-renew-no-plaintext", branch.phase_turn)
    store(tmp_path / "bob", [LOCAL])
    scenario._run_phase("16-model-revoke-withdraws", branch.phase_revoke)
    assert [row["status"] for row in scenario.results] == ["FAIL", "FAIL"]
    assert gateway.posts == []


def test_one_failing_stop_does_not_keep_the_others_from_running(runner):
    fixture = importlib.import_module("_model_gateway_fixture")
    stopped: list[str] = []

    def broken() -> None:
        raise OSError("stop failed")

    failed = fixture.close_all({"a": broken, "b": lambda: stopped.append("b"), "c": lambda: stopped.append("c")})
    assert failed == ["a"] and stopped == ["b", "c"]


class FakeMagpie:
    """Stands in for one isolated gateway: Alice's chat goes to the real synthetic upstream."""

    stored: dict[str, str] = {}

    def __init__(self, binary: str, env: dict[str, str], log: Path) -> None:
        self.env = {**env, "XDG_CONFIG_HOME": str(log.parent / "config")}
        self.port = 1
        self.url = ""
        self.key = ""

    def start(self) -> dict[str, object]:
        return {"version": "0.0.0", "receiptMatchesPinnedAddress": True}

    def unexpected_hosts(self) -> list[str]:
        return []

    def expect(self, name: str, port: int) -> None:
        return None

    def cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        if args == ("presets",):
            return subprocess.CompletedProcess(args, 0, "".join(f"magpie provider add {name} <key>\n" for name in "anthropic deepseek openai openrouter synthetic".split()), "")
        values = dict(arg.split("=", 1) for arg in args if "=" in arg)
        self.url, self.key = values["url"], values["key"]
        config = Path(self.env["XDG_CONFIG_HOME"]) / "magpie"
        config.mkdir(parents=True, exist_ok=True)
        row = {"id": args[2], "chat": self.url, **self.stored}
        (config / "providers.json").write_text(json.dumps({"providers": [row]}))
        return subprocess.CompletedProcess(args, 0, "", "")

    def models(self) -> list[str]:
        return ["mobe-e2e-local/e2e-model"]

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


def test_gateway_phase_stops_before_any_prompt_when_an_address_is_outside(scenario, monkeypatch):
    model = importlib.import_module("_service_grant_model")
    monkeypatch.setattr(model, "IsolatedMagpie", FakeMagpie)
    monkeypatch.setattr(FakeMagpie, "stored", {"anthropic": "https://api.synthetic.new/anthropic"})
    monkeypatch.setattr(FakeMagpie, "chat", lambda *args, **kwargs: pytest.fail("a prompt was sent"))
    monkeypatch.setattr(model, "magpie_version", lambda binary, env: "0.0.0")
    branch = scenario.model_branch
    try:
        scenario._run_phase("11-model-gateways-and-upstream", branch.phase_gateways)
    finally:
        branch.close()
    assert scenario.results[0]["status"] == "FAIL"
    assert branch.ready("modelGateways") is False


def prepare_recipient(scenario, provider: dict[str, object], *, ledger_mode: int = 0o600) -> str:
    fixture = importlib.import_module("_model_gateway_fixture")
    branch = scenario.model_branch
    branch.grant_id = GRANT
    scenario.devices["a"] = SimpleNamespace(owner=GRANTOR)
    org = importlib.import_module("_service_grant_fixture").ORG
    ident = fixture.provider_id(org, GRANTOR, GRANT)
    state = scenario.b.root / "state"
    (state / "model-provider").mkdir(parents=True)
    (state / "model-provider/admin.json").write_text(json.dumps({"phase": "active", "name": "n", "secret": ADMIN}))
    (state / "logs").mkdir()
    event = {"event": "service.grant.gateway.state", "org": org, "grantor": GRANTOR, "grantId": GRANT, "state": "ready"}
    (state / "logs/daemon.jsonl").write_text(json.dumps(event) + "\n")
    ledger = state / "service-grants/gateway-ledger.json"
    ledger.parent.mkdir()
    ledger.write_text(json.dumps({"version": 1, "owned": [[org, GRANTOR, GRANT]]}))
    ledger.chmod(ledger_mode)
    rows = {ident: {"id": ident, "name": ident, **provider}}
    branch.expected = {}
    branch.magpies["b"] = SimpleNamespace(
        expect=branch.expected.__setitem__,
        refuse=lambda reason: None,
        models=lambda: [f"{ident}/mobe-e2e-local/e2e-model"],
        providers=lambda token: rows if token == ADMIN else {},
    )
    return ident


def recipient_phase(scenario, monkeypatch) -> dict[str, object]:
    received = {"effective": True, "keyStored": False, "entryId": None, "service": {"kind": "model-gateway"}}
    monkeypatch.setattr(scenario, "_received", lambda daemon, grant: received if daemon is scenario.b else None)
    monkeypatch.setattr(scenario, "_connect", lambda daemon, name: 30001)
    scenario._run_phase("13-model-recipient-provider", scenario.model_branch.phase_provider)
    return scenario.results[-1]


@pytest.mark.parametrize("same_grant", [True, False])
def test_recipient_requires_its_own_ready_event_even_if_magpie_already_lists_the_model(scenario, monkeypatch, same_grant):
    model = importlib.import_module("_service_grant_model")
    prepare_recipient(scenario, {"chat": "http://127.0.0.1:30001/v1", "keyList": None, "preset": ""})
    log = scenario.b.root / "state/logs/daemon.jsonl"
    event = json.loads(log.read_text())
    log.write_text(json.dumps({**event, "state": "pending"}) + "\n")
    if not same_grant:
        event["grantId"] = "sg." + "b" * 26

    def wait(label, probe, accepted, *, timeout):
        assert 0 < timeout <= model.WAIT_SECONDS
        value = probe()
        if accepted(value):
            return value
        assert value == ["pending"]
        with log.open("a") as output:
            output.write(json.dumps(event) + "\n")
        value = probe()
        if not accepted(value):
            raise model.ScenarioFailure(label)
        return value

    monkeypatch.setattr(scenario.model_branch, "wait", wait)
    row = recipient_phase(scenario, monkeypatch)
    assert row["status"] == ("PASS" if same_grant else "FAIL")
    assert row["gatewayStates"] == (["pending", "ready"] if same_grant else ["pending"])
    assert scenario.model_branch.ready("modelProvider") is same_grant


def test_recipient_phase_accepts_one_key_less_provider_and_protects_the_admin_key(runner, scenario, tmp_path, monkeypatch):
    ident = prepare_recipient(scenario, {"chat": "http://127.0.0.1:30001/v1", "keyList": None, "preset": ""})
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(tmp_path / "artifacts"))
    row = recipient_phase(scenario, monkeypatch)
    assert row["status"] == "PASS", row
    assert row["providerId"] == ident
    assert scenario.model_branch.expected == {ident: 30001}
    assert row["modelId"] == "/mobe-e2e-local/e2e-model"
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


SHAPE_MISMATCHES = [
    ("nameIsId", {"name": "another"}),
    ("chatIsMapping", {"chat": "http://127.0.0.1:30002/v1"}),
    ("noKey", {"keyList": [{"id": "k"}]}),
    ("noPreset", {"preset": "openai"}),
]


def assert_no_send(fixture, magpie, model: str, posts: list[str]) -> None:
    before = len(posts)
    with contextlib.suppress(fixture.UnsafeProvider):
        magpie.chat(model, "later")
    with contextlib.suppress(fixture.UnsafeProvider):
        fixture.StreamWatch(magpie, model, "later").join(10)
    assert len(posts) == before


@pytest.mark.parametrize(("check", "change"), SHAPE_MISMATCHES)
def test_recipient_phase_mismatch_ends_every_later_send(scenario, gateway, monkeypatch, tmp_path, check, change):
    ident = prepare_recipient(scenario, {})
    fixture, bob = guarded(tmp_path / "bob", gateway.port, [{"id": "p", "chat": "http://127.0.0.1:30001/v1"}])
    store(tmp_path / "bob", [{"id": ident, "chat": "http://127.0.0.1:30001/v1"}])
    bob.ports.clear()
    provider = {"name": ident, "chat": "http://127.0.0.1:30001/v1", "keyList": None, "preset": "", **change}
    monkeypatch.setattr(bob, "providers", lambda token: {ident: provider})
    monkeypatch.setattr(bob, "models", lambda: [f"{ident}/mobe-e2e-local/e2e-model"])
    scenario.model_branch.magpies["b"] = bob
    row = recipient_phase(scenario, monkeypatch)
    assert (row["status"], row["providerChecks"][check]) == ("FAIL", False)
    assert_no_send(fixture, bob, f"{ident}/mobe-e2e-local/e2e-model", gateway.posts)


@pytest.mark.parametrize(("check", "change"), SHAPE_MISMATCHES)
def test_smoke_mismatch_ends_every_later_send(runner, gateway, monkeypatch, tmp_path, check, change):
    smoke = runpy.run_path(str(RUNNER.parent / "run-service-grant-model-smoke.py"))["smoke"]
    fixture = importlib.import_module("_model_gateway_fixture")
    mapping: dict[str, object] = {}

    def reconcile(env, root, grant_id, port):
        ident = fixture.provider_id("group-demo", "mobe:e2e-033-smoke-alice", grant_id)
        mapping.update(ident=ident, port=port)
        rows = [] if port is None else [{"id": ident, "chat": f"http://127.0.0.1:{port}/v1"}]
        config = Path(env["XDG_CONFIG_HOME"]) / "magpie"
        (config / "providers.json").write_text(json.dumps({"providers": rows}))
        ledger = root / "state/service-grants/gateway-ledger.json"
        ledger.write_text(json.dumps({"version": 1, "owned": []}))
        return {"states": [["group-demo", "g", grant_id, "ready"]]}

    class Magpie(fixture.IsolatedMagpie):
        made: list["Magpie"] = []

        def __init__(self, binary, env, log):
            super().__init__(binary, env, log, proxy=False)
            self.presets = frozenset()
            Magpie.made.append(self)

        def start(self, timeout: float = 30):
            return {}

        def models(self):
            return [f"{mapping['ident']}/mobe-e2e-local/e2e-model"]

        def providers(self, token):
            chat = f"http://127.0.0.1:{mapping['port']}/v1"
            return {mapping["ident"]: {"name": mapping["ident"], "chat": chat, "keyList": None, "preset": "", **change}}

    def add_local_provider(magpie, url, key):
        config = Path(magpie.env["XDG_CONFIG_HOME"]) / "magpie"
        (config / "providers.json").write_text(json.dumps({"providers": [{"id": "mobe-e2e-local", "chat": url}]}))
        magpie.expect("mobe-e2e-local", int(url.removesuffix("/v1").rsplit(":", 1)[1]))

    for name, value in {
        "IsolatedMagpie": Magpie, "add_local_provider": add_local_provider, "reconcile": reconcile,
        "admin_token": lambda root: ADMIN, "magpie_version": lambda binary, env: "0.0.0",
        "proxy_v2_answer": lambda port: "400", "free_port": lambda: gateway.port,
    }.items():
        monkeypatch.setitem(smoke.__globals__, name, value)
    checks: dict[str, object] = {}
    with contextlib.suppress(AssertionError):
        smoke(tmp_path / "smoke", fake_binary(tmp_path), checks, set())
    assert checks["providerShape"][check] is False
    assert len(gateway.posts) == 1
    assert_no_send(fixture, Magpie.made[1], f"{mapping['ident']}/mobe-e2e-local/e2e-model", gateway.posts)


def test_a_missing_provider_of_bob_is_refused_before_any_withdrawal(gateway, tmp_path):
    fixture, bob = guarded(tmp_path / "bob", gateway.port, [])
    assert_no_send(fixture, bob, "p/m", gateway.posts)


def test_a_missing_provider_of_alice_is_always_refused(gateway, tmp_path):
    fixture, alice = guarded(tmp_path / "alice", gateway.port, [])
    assert_no_send(fixture, alice, "p/m", gateway.posts)
    _, bob = guarded(tmp_path / "bob", gateway.port, [LOCAL])
    _, bob.behind = guarded(tmp_path / "behind", gateway.port, [])
    assert_no_send(fixture, bob, "p/m", gateway.posts)


def answering(monkeypatch, fixture, root: Path) -> list[str]:
    """Answer chats like a gateway that serves only while a provider is stored."""

    prompts: list[str] = []

    def request(port, method, path, body=None, **_kwargs):
        prompt = body["messages"][0]["content"]
        prompts.append(prompt)
        rows = json.loads((root / "config/magpie/providers.json").read_text())["providers"]
        message = {"content": f"e2e-033:{prompt}"}
        return (200, json.dumps({"choices": [{"message": message}]}).encode()) if rows else (404, b"{}")

    monkeypatch.setattr(fixture, "_request", request)
    return prompts


def withdrawing_branch(scenario, monkeypatch, tmp_path, ident: str):
    """Bob serving ``ident``; a wait for its withdrawal empties his store first."""

    model = importlib.import_module("_service_grant_model")
    root = tmp_path / "bob"
    fixture, bob = guarded(root, 1, [{"id": ident, "chat": "http://127.0.0.1:30001/v1"}])
    bob.ports.clear()
    bob.expect(ident, 30001)
    branch = scenario.model_branch
    branch.magpies["b"], branch.ident, branch.model, branch.token = bob, ident, f"{ident}/m", ADMIN
    branch.upstream = SimpleNamespace(calls=[])
    scenario.devices["a"] = SimpleNamespace(owner=GRANTOR)

    def wait(label, probe, accepted, timeout=0):
        if "withdrawn after expiry" in label:
            store(root, [])
        value = probe()
        assert accepted(value), label
        return value

    monkeypatch.setattr(branch, "wait", wait)
    monkeypatch.setattr(bob, "providers", lambda token: {})
    monkeypatch.setattr(model, "gateway_states", lambda *args: ["removed"])
    return model, branch, answering(monkeypatch, fixture, root), root


def test_bob_may_miss_the_provider_once_the_grant_is_revoked(scenario, monkeypatch, tmp_path):
    model, branch, prompts, root = withdrawing_branch(scenario, monkeypatch, tmp_path, "p")

    def revoke(*args, **kwargs):
        store(root, [])
        return {"revoked": True}

    held = SimpleNamespace(chunks=2, outcome="closed-before-done", ended_at=None, join=lambda timeout: None)
    monkeypatch.setattr(model, "StreamWatch", lambda *args: held)
    monkeypatch.setattr(scenario.a, "command", revoke)
    monkeypatch.setattr(scenario, "_service_row", lambda daemon, name: None)
    monkeypatch.setattr(branch.magpies["b"], "models", lambda: [])
    ledger = scenario.b.root / "state/service-grants/gateway-ledger.json"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({"owned": []}))
    scenario._run_phase("16-model-revoke-withdraws", branch.phase_revoke)
    assert scenario.results[-1]["status"] == "PASS", scenario.results[-1]
    assert prompts == ["after-revoke"]


def test_bob_may_miss_the_provider_once_the_grant_expired(scenario, monkeypatch, tmp_path):
    fixture = importlib.import_module("_model_gateway_fixture")
    ident = fixture.provider_id(importlib.import_module("_service_grant_fixture").ORG, GRANTOR, GRANT)
    model, branch, prompts, _root = withdrawing_branch(scenario, monkeypatch, tmp_path, ident)
    monkeypatch.setattr(model, "EXPIRY_SECONDS", 0)
    monkeypatch.setattr(scenario.a, "command", lambda *args, **kwargs: {"grant": {"grantId": GRANT}})
    monkeypatch.setattr(scenario, "_device_target", lambda role: role)
    monkeypatch.setattr(scenario, "_received", lambda daemon, grant: {"effective": True})
    monkeypatch.setattr(scenario, "_connect", lambda daemon, name: 30001)
    monkeypatch.setattr(branch.magpies["b"], "models", lambda: [f"{ident}/m"])
    scenario._run_phase("17-model-expiry-withdraws", branch.phase_expiry)
    assert scenario.results[-1]["status"] == "PASS", scenario.results[-1]
    assert prompts[-1] == "after-expiry" and len(prompts) == 2
