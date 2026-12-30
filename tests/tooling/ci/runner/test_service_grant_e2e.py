from __future__ import annotations

import importlib
import json
import runpy
import socket
import socketserver
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.configuration.network_profile import NetworkProfile

ROOT = Path(__file__).resolve().parents[4]
RUNNER = ROOT / "contract/e2e/run-service-grant.py"
ISSUER = "https://staging.example.test"
CLIENT = "public-test-client"
SECRET = "sensitive-value-for-e2e-033-tests"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(RUNNER.parent))
    return runpy.run_path(str(RUNNER))


@pytest.mark.parametrize("ambient_config", [False, True])
def test_role_isolation_precedes_all_guards_and_logins(runner, tmp_path, monkeypatch, ambient_config):
    host = tmp_path / "fake-host"
    settings = host / "magpie" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b'{"synthetic":true}\n')
    for key in ("HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "PYTHONPATH"):
        monkeypatch.setenv(key, str(host))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    if ambient_config:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(host))
    profile = NetworkProfile(org="fixture", issuer=ISSUER, client_id=CLIENT)
    scenario = runner["Scenario"](tmp_path / "run", Path("mobe"), "sidecar", {}, profile, magpie="fixture-magpie")
    scenario_globals = scenario.login.__globals__
    monkeypatch.setitem(scenario_globals, "read_onboarding_identity", lambda home: (None, None, SimpleNamespace(user_id=home.parent.name, device_uid=home.parent.name)))
    started = []

    def login(daemon, index, *_args, **_kwargs):
        for role, current in scenario.daemons.items():
            env = current.env
            assert "PYTHONPATH" not in env
            for key, name in (("HOME", ""), ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache"),
                              ("XDG_STATE_HOME", "local-state"), ("HARNESS_STATE_DIR", "state"), ("MOBE_HOME", "home")):
                assert Path(env[key]) == current.root / name
                assert Path(env[key]).is_dir()
            assert (current.root / "config/magpie/settings.json").is_file()
            assert env["PATH"].split(":")[0] == str(current.root / "magpie-guard")
        started.append(index)
        role = daemon.root.name
        return SimpleNamespace(device=SimpleNamespace(owner=role, device_id=role), secret_literals=lambda: ())

    try:
        scenario.login(SimpleNamespace(accounts=(), login=login))
    finally:
        assert {path.relative_to(host): path.read_bytes() for path in host.rglob("*") if path.is_file()} == {
            Path("magpie/settings.json"): b'{"synthetic":true}\n',
        }
    assert started == [0, 1, 2]


def test_grant_response_can_name_devices_but_cannot_return_a_secret(runner, tmp_path, monkeypatch):
    from mobe.core.domain.cells.service_grants.models import (
        GrantRecipient, ServiceEndpoint, ServiceGrant, StoredServiceGrant, grant_view,
    )

    profile = NetworkProfile(org="fixture", issuer=ISSUER, client_id=CLIENT)
    scenario = runner["Scenario"](tmp_path, Path("mobe"), "sidecar", {}, profile)
    grant = ServiceGrant(1, "sg." + "a" * 26, ServiceEndpoint("sender-device", 20000, "echo", "tcp", ""),
                         GrantRecipient("receiver-fixture", "receiver-device"), 1)
    view = grant_view(StoredServiceGrant("group-demo", "sender-fixture", grant), now_ms=2, effective=True)
    roles = [("sender-fixture", "sender-device"), ("receiver-fixture", "receiver-device"), ("other-fixture", "other-device")]
    monkeypatch.setitem(scenario.login.__globals__, "read_onboarding_identity", lambda home: (None, None, SimpleNamespace(user_id=home.parent.name, device_uid=home.parent.name)))

    def login(_daemon, index, *_args, protected, protect_identity=True):
        owner, device_id = roles[index]
        protected.add(SECRET)
        if protect_identity:
            protected.update((owner, device_id))
        return SimpleNamespace(device=SimpleNamespace(owner=owner, device_id=device_id), secret_literals=lambda: (owner, device_id))

    scenario.login(SimpleNamespace(accounts=(), login=login))
    result = {"ok": True, "grant": view}
    monkeypatch.setattr(scenario.a, "command", lambda *_args, **_kwargs: result)
    assert scenario._grant("receiver-fixture/receiver-device", "echo", credential=True) == result
    with pytest.raises(AssertionError, match="protected value"):
        runner["_publish"](result, scenario.protected | scenario.evidence_identifiers)
    result["leak"] = SECRET
    with pytest.raises(AssertionError, match="protected value"):
        scenario._grant("receiver-fixture/receiver-device", "echo", credential=True)


def test_echo_bridge_uses_no_idle_timeout_after_setup(runner, monkeypatch):
    fixture = importlib.import_module("_service_grant_fixture")
    timeouts = []
    monkeypatch.setattr(fixture.EchoBackend, "_pump", staticmethod(lambda source, target: timeouts.append(source.gettimeout())))
    with socket.create_server(("127.0.0.1", 0)) as listener:
        bridge = object.__new__(fixture.EchoBackend)
        bridge._lock, bridge._active = threading.Lock(), set()
        bridge.accepted_count, bridge.observed_keys = 0, []
        bridge.tcp = SimpleNamespace(server_address=listener.getsockname())
        local, peer = socket.socketpair()
        with local, peer:
            header = b"\r\n\r\n\x00\r\nQUIT\n\x21\x11\x00\x10" + b"\x00" * 12 + b"\xe0\x00\x01k"
            peer.sendall(header)
            fixture.EchoBackend._handle_bridge(bridge, local)
    assert bridge.accepted_count == 1
    assert timeouts == [None, None]


def test_cli_only_accepts_invitation_scope(runner, capsys):
    parse = runner["parse_args"]
    assert parse(["--invitation-only"]).invitation_only
    assert not parse([]).invitation_only
    for args in (["--issuer", SECRET], ["--profile", SECRET], [SECRET]):
        with pytest.raises(SystemExit) as caught:
            parse(args)
        assert caught.value.code == 2
        assert SECRET not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (1, {"ok": True}, "exited with status 1"),
        (0, {"ok": False, "code": SECRET}, "unclassified failure"),
        (0, {"ok": 1}, "unclassified failure"),
        (0, ["unexpected"], "no structured result"),
        (0, SECRET, "no structured result"),
        (1, {"ok": False, "code": "DAEMON_RESTORING"}, "DAEMON_RESTORING"),
        (1, {"ok": False, "code": "IDENTITY_CONFLICT"}, "IDENTITY_CONFLICT"),
    ],
)
def test_cli_rejects_unconfirmed_success_with_safe_errors(runner, status, body, expected):
    ops = importlib.import_module("_service_grant_runtime")
    output = body if isinstance(body, str) else json.dumps(body)
    result = subprocess.CompletedProcess([SECRET], status, output, SECRET)
    with pytest.raises(ops.ScenarioFailure, match=expected) as caught:
        ops.checked_result(result, "org.join")
    assert SECRET not in "".join(traceback.format_exception(caught.value))


def test_cli_accepts_only_success_and_keeps_invite_off_argv(runner, tmp_path, monkeypatch):
    ops = importlib.import_module("_service_grant_runtime")
    daemon = ops.ServiceGrantDaemon(Path("mobe"), tmp_path, "b")

    def run(argv, **kwargs):
        assert argv == ["mobe", "org", "join", "-", "--json"]
        assert kwargs["input"] == SECRET
        assert kwargs["capture_output"] is True
        return subprocess.CompletedProcess(argv, 0, '{"ok":true}', SECRET)

    monkeypatch.setattr(ops.subprocess, "run", run)
    assert daemon.command("org", "join", "-", "--json", stdin=SECRET) == {"ok": True}


def test_transient_request_error_drops_payload(runner, tmp_path, monkeypatch):
    ops = importlib.import_module("_service_grant_runtime")
    daemon = ops.ServiceGrantDaemon(Path("mobe"), tmp_path, "b")

    def fail(*args, **kwargs):
        raise ops.ipc_errors.transient_error_from_code("DAEMON_RESTORING", SECRET)

    monkeypatch.setattr(ops, "daemon_request_once", fail)
    with pytest.raises(ops.ScenarioFailure, match="org.invite: DAEMON_RESTORING") as caught:
        daemon.request("org.invite", {"user": SECRET})
    assert SECRET not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("field", ["user_id", "device_uid", "device_id", "owner"])
def test_requires_pairwise_distinct_committed_roles(runner, field):
    ops = importlib.import_module("_service_grant_runtime")
    subjects = [SimpleNamespace(user_id=role, device_uid=role) for role in "abc"]
    devices = [SimpleNamespace(owner=role, device_id=role) for role in "abc"]
    ops.require_distinct_roles(devices, subjects)
    rows = devices if field in {"device_id", "owner"} else subjects
    setattr(rows[1], field, getattr(rows[0], field))
    with pytest.raises(ops.ScenarioFailure, match="distinct"):
        ops.require_distinct_roles(devices, subjects)


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [(TimeoutError(), "echo-timeout"), (ConnectionResetError(), "closed"), (b"", "closed"), (b"pong", "wrong-echo")],
)
def test_echo_probe_does_not_confuse_timeout_or_wrong_reply_with_close(runner, outcome, expected):
    from unittest.mock import Mock

    fixtures = importlib.import_module("_service_grant_fixture")
    client = Mock()
    client.recv.side_effect = [outcome]
    assert fixtures.echo_outcome(client, b"ping") == expected


@pytest.mark.parametrize("value", [SECRET, "rotated-fixture-key", "invite-fixture-token", "ABCD-EFGH"])
def test_publish_refuses_every_remembered_secret(runner, tmp_path, monkeypatch, value):
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(tmp_path / "artifacts"))
    secrets = [SECRET, "rotated-fixture-key", "invite-fixture-token", "ABCD-EFGH"]
    publish = runner["_publish"]
    with pytest.raises(AssertionError, match="evidence contained a protected value") as caught:
        publish({"nested": [{"value": value}]}, secrets)
    assert value not in str(caught.value)
    assert not (tmp_path / "artifacts").exists()
    path = publish({"result": "BLOCKED"}, secrets)
    assert json.loads(path.read_text()) == {"result": "BLOCKED"}
    assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("source", ["received", "filename"])
def test_recipient_failure_evidence_rejects_unregistered_values(runner, tmp_path, monkeypatch, source):
    scenario_type = runner["Scenario"]
    profile = NetworkProfile(org="fixture", issuer=ISSUER, client_id=CLIENT)
    scenario = scenario_type(tmp_path, Path("mobe"), "/fixture/sidecar", {}, profile)
    scenario.direct_grant_id = "sg." + "a" * 26
    scenario.remote_port = 20000
    entry = "grant." + "a" * 52
    inventory = scenario.b.root / "home" / "secrets" / "providers"
    inventory.mkdir(parents=True)
    (inventory / f"{entry}.json").write_text("{}")
    if source == "filename":
        (inventory / f"grant.{SECRET}.json").write_text("{}")
    keyed = {"effective": True, "keyStored": True, "entryId": entry, "serviceName": "echo-bob", "connected": False}
    received = {**keyed, "entryId": SECRET} if source == "received" else keyed
    monkeypatch.setattr(scenario, "_received", lambda *args: received)
    monkeypatch.setattr(scenario, "_wait_key", lambda *args: keyed)
    monkeypatch.setattr(scenario, "_service_row", lambda *args: None)
    monkeypatch.setattr(scenario.b, "command", lambda *args: {"entry": {"name": "echo-bob", "remotePort": 20000}})
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(tmp_path / "artifacts"))

    scenario._run_phase("recipient", scenario.phase_recipient)
    path = runner["_publish"]({"steps": scenario.results}, scenario.protected)
    evidence = path.read_text()
    assert scenario.results[0]["status"] == "FAIL"
    assert scenario.results[0]["checks"] == ["invalid grant provider entry id"]
    assert SECRET not in evidence
    assert scenario.results[0]["receivedGrantWithKey"]["entryId"] == entry


@pytest.fixture
def serving_daemon(runner, tmp_path, monkeypatch):
    ops = importlib.import_module("_service_grant_runtime")
    daemon = ops.ServiceGrantDaemon(Path("mobe"), tmp_path, "a")
    daemon.env["MOBE_INIT_READY_TIMEOUT"] = "90"
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "daemon.lock").touch()
    monkeypatch.setattr(daemon, "require_network_isolated", lambda: None)
    return ops, daemon


def test_start_drops_init_reply_from_traceback(serving_daemon, monkeypatch):
    ops, daemon = serving_daemon
    monkeypatch.setattr(daemon, "command", lambda *args: {"ok": True, "running": False, "detail": SECRET})
    with pytest.raises(ops.ScenarioFailure, match="daemon startup checks failed") as caught:
        daemon.start()
    assert SECRET not in str(caught.value)
    assert SECRET not in "".join(traceback.format_exception(caught.value))


def test_start_passes_init_harness_timeout_with_no_service(serving_daemon, monkeypatch):
    ops, daemon = serving_daemon

    def run(argv, **kwargs):
        assert argv == ["mobe", "init", "--no-service", "--json"]
        assert kwargs["timeout"] == ops.init_harness_timeout(daemon.env) == 135
        return subprocess.CompletedProcess(argv, 0, '{"ok":true,"running":true,"pid":123}')

    monkeypatch.setattr(ops.subprocess, "run", run)
    daemon.start()


@pytest.mark.parametrize("alive", [True, False])
def test_missing_socket_requires_started_process_exit(serving_daemon, monkeypatch, alive):
    ops, daemon = serving_daemon
    monkeypatch.setattr(daemon, "command", lambda *args: {"ok": True, "running": True, "pid": 123})
    probes = []

    def probe(pid):
        probes.append(pid)
        if not alive:
            raise ProcessLookupError

    monkeypatch.setattr(ops, "probe_process", probe)
    daemon.start()
    daemon.stop()
    if alive:
        with pytest.raises(ops.ScenarioFailure, match="daemon process exit unconfirmed"):
            daemon.wait_stopped(timeout=0)
    else:
        daemon.wait_stopped(timeout=0)
        daemon.stop()
        daemon.wait_stopped(timeout=0)
    assert probes == [123]


def test_unconfirmed_daemon_exit_fails_runner_and_retains_root(runner, tmp_path, monkeypatch):
    ops = importlib.import_module("_service_grant_runtime")
    main = runner["main"]
    relay = SimpleNamespace(returncode=0, stdin=None, stdout=None, stderr=None)
    retained = []

    def run(scenario, accounts, **kwargs):
        daemon = scenario.a
        retained.append(scenario.root)
        scenario.attempted_roles.add("a")
        (daemon.root / "state").mkdir(parents=True)
        (daemon.root / "state" / "daemon.lock").touch()
        wait_stopped = daemon.wait_stopped
        monkeypatch.setattr(daemon, "wait_stopped", lambda timeout: wait_stopped(0))
        monkeypatch.setattr(daemon, "command", lambda *args: {"ok": True, "running": True, "pid": 123})
        monkeypatch.setattr(daemon, "require_no_external_triggers", lambda: None)
        monkeypatch.setattr(daemon, "tailcat_forwarding", False)
        monkeypatch.setattr(daemon, "require_network_isolated", lambda: None)
        daemon.start()

    monkeypatch.setattr(ops, "probe_process", lambda pid: None)
    monkeypatch.setattr(runner["Scenario"], "run", run)
    profile = NetworkProfile(org="fixture", issuer=ISSUER, client_id=CLIENT)
    monkeypatch.setitem(main.__globals__, "load_verified_invite_accounts", lambda env: SimpleNamespace(
        profile=profile, require_reachable=lambda: None,
    ))
    monkeypatch.setitem(main.__globals__, "short_temp_root", lambda: tmp_path)
    monkeypatch.setitem(main.__globals__, "_binaries", lambda: (Path("mobe"), "fixture", "fixture"))
    monkeypatch.setitem(main.__globals__, "_start_relay", lambda path: (relay, {"host": "127.0.0.1"}))
    monkeypatch.setitem(runner["TAILCAT"], "_stop_labrelay", lambda process: None)
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(tmp_path / "artifacts"))

    assert main([]) == 1
    assert retained[0].is_dir()
    path, = (tmp_path / "artifacts").glob("*/e2e-033-evidence.json")
    evidence = json.loads(path.read_text())
    assert evidence["result"] == "FAIL"
    assert evidence["teardown"]["unconfirmedDaemonRoles"] == ["a"]
    assert evidence["teardown"]["rootRetained"] is True


def test_missing_unix_server_capability_blocks_before_launch(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(RUNNER.parent))
    monkeypatch.delattr(socketserver, "ThreadingUnixStreamServer", raising=False)
    for module in ("_service_grant_fixture", "_service_grant_scenario"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(tmp_path / "artifacts"))
    try:
        main = runpy.run_path(str(RUNNER))["main"]
        monkeypatch.setitem(main.__globals__, "_binaries", lambda: pytest.fail("checked binaries before host capability"))
        assert main([]) == 3
        path, = (tmp_path / "artifacts").glob("*/e2e-033-evidence.json")
        evidence = json.loads(path.read_text())
        assert evidence["result"] == "BLOCKED"
        assert evidence["steps"] == [
            {"step": "prerequisite", "status": "BLOCKED", "detail": "requires a POSIX host with Unix sockets"},
        ]
    finally:
        for module in ("_service_grant_fixture", "_service_grant_scenario"):
            sys.modules.pop(module, None)


@pytest.mark.parametrize("failure", ["provider", "recipient", "stale", "ambiguous", None])
def test_revoke_window_requires_its_own_organisation_on_both_sides(monkeypatch, tmp_path, failure):
    monkeypatch.syspath_prepend(str(RUNNER.parent / "product"))
    grant = importlib.import_module("revoke_grant")
    selected, verified, opened = [], [], []

    def role(name):
        def request(method, params):
            if method == "org.use":
                assert params == {"org": grant.ORG}
                selected.append(name)
                return {"current": "unrelated" if name == failure else grant.ORG}
            assert method == "org.list" and not params
            assert name in selected
            verified.append(name)
            stale = name == "recipient" and failure == "stale"
            return {"orgs": [
                {"org": "unrelated", "current": stale or failure == "ambiguous"},
                {"org": grant.ORG, "current": not stale},
            ]}

        return SimpleNamespace(root=tmp_path / name, request=request)

    lab = SimpleNamespace(a=role("provider"), b=role("recipient"))

    ports = [10001, 10002, 10003]
    ids = ["shared", "direct"]

    def launch(argv, **kwargs):
        assert json.loads(kwargs["env"]["MOBE_TEST_GRANT_IDS"]) == ids
        assert json.loads(kwargs["env"]["MOBE_TEST_GRANT_MAPPINGS"]) == ports
        opened.append(argv[-2:])
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(grant, "subprocess", SimpleNamespace(run=launch, DEVNULL=subprocess.DEVNULL))
    if failure:
        with pytest.raises(importlib.import_module("_local_members").Unavailable):
            grant.window(lab, ports, ids)
        assert not opened
    else:
        grant.window(lab, ports, ids)
        assert selected == verified == ["provider", "recipient"]
        assert opened == [[str(lab.a.root), str(lab.b.root)]]
