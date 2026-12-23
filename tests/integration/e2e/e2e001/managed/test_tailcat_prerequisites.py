"""Docker mesh uses the current real device, membership and private-slot contract."""

import json
import shlex
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest

from tests.integration.e2e.e2e001.test_e2e001_container_owner import load_runner


def test_image_builds_current_linux_sidecar_and_labrelay():
    runner = load_runner()
    text = (runner.ROOT / "contract/e2e/docker/Dockerfile").read_text()
    assert "COPY sidecar/mobe-tailcat" in text
    assert "golang:1.27.4" in text
    assert "./cmd/mobe-tailcat-labrelay" in text
    assert "./cmd/mobe-tailcat" in text
    assert "CGO_ENABLED=0" in text


def test_container_uses_private_backend_and_owned_relay():
    runner = load_runner()
    runner._DERP.update({"host": "172.29.31.2", "derpPort": 12345, "stunPort": 12346, "insecureForTests": True})
    env = runner.container_environment(runner.NODES[0])
    assert env["MOBE_ZENOH_LISTEN"] == "unixsock-stream//data/home/net/zenoh.sock"
    assert "MOBE_ZENOH_CONNECT" not in env
    assert env["MOBE_FORWARDING"] == "on"
    assert env["MOBE_TAILCAT_BINARY"] == "/opt/mobe/bin/mobe-tailcat"
    assert json.loads(env["MOBE_TAILCAT_DERP"])["host"] == "172.29.31.2"
    assert env["MOBE_PEER_DISCOVERY"] == env["MOBE_ZENOH_GOSSIP"] == "0"
    assert env["MOBE_USAGE_DISABLE"] == "1"


def test_entrypoint_initializes_device_without_replacing_pid_one():
    runner = load_runner()
    text = (runner.ROOT / "contract/e2e/docker/entrypoint.sh").read_text()
    setup, exec_prefix, command = text.partition("\nexec ")
    assert "ensure_device_key" in setup
    assert "device_id=os.environ[\"MOBE_NODE_ID\"]" in setup
    assert exec_prefix
    interpreter, option, bootstrap, *daemon_args = shlex.split(command)
    assert (interpreter, option) == ("/app/.venv/bin/python", "-c")
    assert daemon_args == ["daemon", "run"]
    assert "with registry_claim_fixture():\n    main()" in bootstrap


@pytest.mark.parametrize("foreign", ["tcp/other-node:7447", "unixsock-stream//outside/slot-00"])
def test_endpoint_proof_refuses_direct_or_foreign_connections(foreign):
    runner = load_runner()
    value = {"zenoh": {
        "listen": ["unixsock-stream//data/home/net/zenoh.sock"], "connect": [foreign],
    }, "forwarding": {"endpoints": [foreign]}}
    with pytest.raises(AssertionError, match="private|slot"):
        runner.assert_managed_endpoints(runner.NODES[0], value)


def test_endpoint_proof_requires_reported_slots_to_be_dialed():
    runner = load_runner()
    slot = "unixsock-stream//data/home/state/tailcat/slots/slot-00"
    runner.assert_managed_endpoints(runner.NODES[0], {
        "zenoh": {"listen": ["unixsock-stream//data/home/net/zenoh.sock"], "connect": [slot]},
        "forwarding": {"endpoints": [slot]},
    })
    with pytest.raises(AssertionError, match="dial|slot"):
        runner.assert_managed_endpoints(runner.NODES[0], {
            "zenoh": {"listen": ["unixsock-stream//data/home/net/zenoh.sock"], "connect": []},
            "forwarding": {"endpoints": [slot]},
        })


def test_org_invite_join_uses_public_lifecycle_and_stdin_only(monkeypatch):
    runner = load_runner()
    space = "fixture-space"
    name = "group-e2e001-fixture"
    invite = "mobe://join#v4.EPHEMERAL_TEST_TOKEN"
    actor = f"agent:e2e:{runner.NODES[1]}:a.aaaaaaaaaaaaaaaaaaaaaaaaaa"
    monkeypatch.setattr(runner, "_ORG_NAMES", {space: name}, raising=False)
    calls = []

    def command(node, *args, **kwargs):
        calls.append((node, args))
        if args == ("org", "invite", name, "--verify-account"):
            return {"ok": True, "link": invite}
        if args == ("ps",):
            return {"daemon": {"owner": "e2e"}}
        if args == ("org", "acl", "grant", name, actor):
            return {"ok": True}
        raise AssertionError(f"must use the public org lifecycle: {args}")

    def execute(argv, **kwargs):
        assert argv == ["docker", "exec", "-i", runner.NODES[1], "mobe", "org", "join", "-", "--json"]
        assert invite not in str(argv)
        assert kwargs["input"] == invite
        return CompletedProcess(argv, 0, json.dumps({"ok": True, "org": name, "steps": [{"ok": True}]}), "")

    def wait(probe, accept, **kwargs):
        value = probe()
        assert accept(value)
        return value

    monkeypatch.setattr(runner, "exec_json", command)
    monkeypatch.setattr(runner.subprocess, "run", execute)
    monkeypatch.setattr(runner, "wait_for", wait)
    runner.invite_org_owner(runner.NODES[0], space, "e2e")
    runner.join_org_space(runner.NODES[1], space, actor=actor)
    assert not any("fs" in args for _, args in calls)
    assert (runner.NODES[0], ("org", "acl", "grant", name, actor)) in calls


def test_docker_login_keeps_account_data_off_argv_and_reports_unreachable(monkeypatch, tmp_path):
    runner = load_runner()
    from _org_network_membership_auth import StagingAccount

    ca_file = tmp_path / "test-ca.pem"
    ca_file.write_text("fixture public CA", encoding="utf-8")
    account = StagingAccount(1, "tester-2@example.test", "private-fixture-password")
    settings = SimpleNamespace(
        profile=SimpleNamespace(issuer="https://issuer.invalid", client_id="mobe"),
        accounts=(None, account), ca_file=ca_file,
    )
    monkeypatch.setattr(runner, "_VERIFIED_INVITES", settings)
    monkeypatch.setattr(runner, "wait_for", lambda *args, **kwargs: None)

    def execute(argv, **kwargs):
        assert argv[-1] == "/app/contract/e2e/docker/login.py"
        assert "PYTHONPATH=/app:/app/contract/e2e" in argv
        assert account.password not in str(argv) and account.email not in str(argv)
        assert kwargs["capture_output"] is True
        assert json.loads(kwargs["input"])[2]["password"] == account.password
        return CompletedProcess(argv, 2, account.password, account.email)

    monkeypatch.setattr(runner.subprocess, "run", execute)
    with pytest.raises(runner.PrerequisiteUnavailable, match="inside Docker") as blocked:
        runner._image_ops.login_container(runner._two_machine_ports(), runner.NODES[1])
    assert account.password not in str(blocked.value)
