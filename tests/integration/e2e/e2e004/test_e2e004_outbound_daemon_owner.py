"""E2E-004 uses a pinned synthetic account for the daemon and the file recipient."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

ROOT = Path(__file__).resolve().parents[4]
RUNNER = ROOT / "contract" / "e2e" / "run-feishu-roundtrip.py"


def load_runner():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(
        "e2e004_outbound_owner_under_test", RUNNER
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    sys.path.insert(0, str(RUNNER.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(RUNNER.parent))
    return module


def test_outbound_daemon_ignores_caller_identity_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MOBE_OWNER", "developer-real-identity")
    monkeypatch.setenv("MOBE_USER_ID", "ou_00000000000000000000000000000000")
    monkeypatch.setenv("MOBE_ZENOH_CONNECT", "tcp/should-be-scrubbed:7447")
    monkeypatch.setenv("MOBE_WORKER_ACTOR", "agent:prod:node:worker")
    monkeypatch.setenv("MOBE_WORKER_SESSION_REF", "production-session")
    runner = load_runner()
    root = tmp_path / "outbound-daemon"
    environment = runner.outbound_daemon_environment(root / "home", root / "state")
    assert "MOBE_OWNER" not in environment
    assert "MOBE_USER_ID" not in environment
    assert environment["MOBE_NETWORK_ISOLATED"] == "1"
    assert environment["MOBE_HOME"] == str(root / "home")
    assert environment["HARNESS_STATE_DIR"] == str(root / "state")
    assert "MOBE_ZENOH_CONNECT" not in environment
    assert "MOBE_WORKER_ACTOR" not in environment
    assert "MOBE_WORKER_SESSION_REF" not in environment


def test_outbound_sender_is_a_daemon_started_member_in_the_attachment_cwd(
    monkeypatch, tmp_path
):
    runner = load_runner()
    executable = tmp_path / "mobe"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o700)
    monkeypatch.setenv("MOBE_BIN", str(executable))

    def raw_ipc(self, method, params):
        raise AssertionError(f"outbound setup used raw daemon IPC {method}")

    monkeypatch.setattr(sys.modules["_daemon_runner"].IsolatedDaemon, "request", raw_ipc)
    monkeypatch.setattr(runner, "injected_app_credentials", lambda: ("app", "fixture"))
    uri = "agent:e2e:e2e004-outbound-file:a.fixture"
    root = tmp_path / "outbound-daemon"
    calls = []

    def cli(*args, **kwargs):
        calls.append((args, dict(args[1])))
        if args[2:4] == ("agent", "create"):
            return {"ok": True, "agent": {"uri": uri}}
        if args[2:4] == ("agent", "start"):
            (root / "worker-sessions" / "1").write_text(f"{uri} minted-ref\n")
            return {"ok": True, "accepted": True, "running": True}
        if args[2:5] == ("agent", "cell", "show"):
            return {"cell": {"revision": 3, "members": [{"ref": "harness", "role": "harness"}], "params": {}}}
        return {"ok": True}

    monkeypatch.setattr(runner, "mobe_cli", cli)
    with ExitStack() as cleanup:
        _, environment, _ = runner.prepare_outbound_daemon(
            tmp_path, chat_id="fixture-chat", cleanup=cleanup
        )
    commands = [args[2:] for args, _ in calls]
    [init_environment] = [env for args, env in calls if args[2:3] == ("init",)]
    assert (Path(init_environment["PATH"].split(os.pathsep)[0]) / "codex").is_file()
    [create] = [command for command in commands if command[:2] == ("agent", "create")]
    assert create[create.index("--name") + 1] == runner.OUTBOUND_SENDER
    personality = Path(create[create.index("--config") + 1])
    assert (personality / "native" / "codex" / "config.toml").is_file()
    [start] = [command for command in commands if command[:2] == ("agent", "start")]
    assert start[2] == "codex" and "--headless" not in start
    assert start[start.index("--name") + 1] == runner.OUTBOUND_SENDER
    cwd = Path(start[start.index("--cwd") + 1])
    assert cwd == (tmp_path / "outbound-workspace").resolve()
    assert not root.is_relative_to(cwd)
    assert commands.index(create) < commands.index(start)
    assert environment["MOBE_WORKER_ACTOR"] == uri
    assert environment["MOBE_WORKER_SESSION_REF"] == "minted-ref"
    [applied] = [command for command in commands if command[:3] == ("agent", "cell", "apply")]
    assert applied[applied.index("--expected-revision") + 1] == "3"
    subject = sys.modules["_daemon_runner"].paired_user_id("e2e")
    assert environment["E2E_OUTBOUND_USER_TARGET"] == f"user:u.{subject}"
    settings = json.loads((root / "home" / "settings.json").read_text())
    assert settings["homeAccount"] == {"owner": "e2e", "userId": subject, "issuer": "https://issuer.invalid"}
    assert not (root / "home" / "secrets" / "login.json").exists()
    config = json.loads((root / "home" / "channels.json").read_text())
    assert config["gateways"][0]["defaultRoute"] == "e2e-outbound-file"


@pytest.mark.skipif(os.name == "nt", reason="outbound fixture uses a POSIX fake Codex wrapper")
@pytest.mark.parametrize("fail_during_setup", (False, True), ids=("bind-cell", "cleanup-after-failure"))
def test_outbound_cell_setup_in_real_daemon_without_lark_credentials(
    monkeypatch: pytest.MonkeyPatch, fail_during_setup: bool
) -> None:
    runner = load_runner()
    executable = Path(sys.executable).with_name("mobe")
    monkeypatch.setenv("MOBE_BIN", str(executable))
    monkeypatch.delenv("MOBE_USER_ID", raising=False)
    monkeypatch.setattr(runner, "injected_app_credentials", lambda: ("app", "fixture"))
    cli = runner.mobe_cli
    failure = runner.ContractFailure("fixture setup failed after daemon init")

    def offline_cli(executable, environment, *args, **kwargs):
        if args[0] == "init":
            home = Path(environment["MOBE_HOME"])
            (home / "channels.json").unlink()
            (home / "secrets" / f"lark-{runner.APP_NAME}.json").unlink()
        elif fail_during_setup and args[:3] == ("agent", "cell", "apply"):
            assert (Path(environment["HARNESS_STATE_DIR"]) / "daemon.sock").exists()
            raise failure
        return cli(executable, environment, *args, **kwargs)

    monkeypatch.setattr(runner, "mobe_cli", offline_cli)
    with TemporaryDirectory(prefix="a16-", dir=runner._flow.short_temp_root()) as temporary:
        root = Path(temporary)
        daemon = root / "outbound-daemon"
        state = daemon / "state"
        environment = runner.outbound_daemon_environment(daemon / "home", state)
        if fail_during_setup:
            with pytest.raises(runner.ContractFailure) as caught, ExitStack() as cleanup:
                runner.prepare_outbound_daemon(root, chat_id="fixture-chat", cleanup=cleanup)
            assert caught.value is failure
        else:
            with ExitStack() as cleanup:
                _, worker, _ = runner.prepare_outbound_daemon(
                    root, chat_id="fixture-chat", cleanup=cleanup
                )
                shown = cli(
                    executable, environment, "agent", "cell", "show", runner.OUTBOUND_SENDER, "--json"
                )
                assert shown["cell"]["params"]["cell.members"]["im"]["adapter"] == runner.APP_NAME
                attachment = root / "outbound-workspace" / "fixture.txt"
                attachment.write_text("offline attachment fixture", encoding="utf-8")
                result = cli(
                    executable, worker, "message", "send",
                    "--from", worker["MOBE_WORKER_ACTOR"],
                    "--to", worker["E2E_OUTBOUND_USER_TARGET"],
                    "--file", str(attachment), "--summary", "offline UID delivery",
                    "--json", "offline UID delivery",
                )
                [delivery] = result["deliveries"]
                subject = sys.modules["_daemon_runner"].paired_user_id("e2e")
                assert delivery["target"] == f"user:u.{subject}"
                assert delivery["accepted"] is True
                assert delivery["queued"] is False
                assert delivery["pushed"] is False
            records = [
                json.loads(line)
                for line in (state / "logs" / "daemon.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            [push] = [
                record for record in records
                if record["event"] == "send.user_push" and record["messageId"] == delivery["messageId"]
            ]
            [target] = push["targets"]
            assert target["adapter"] == runner.APP_NAME
            assert target["reason"] == "adapter-unconfigured"
        assert not (state / "daemon.sock").exists()
