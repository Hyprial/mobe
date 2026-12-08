"""Card 88fa866a: E2E-004's second isolated daemon must carry its own owner.

Controlled #4971 was the first run to reach A16 (outbound-file-route) after
#399 fixed the DM lookup, and `mobe init` for the outbound-daemon home refused
to start: "user identity is not set: MOBE_OWNER is unset or empty".  The home
is built by the 004 runner itself, not by _daemon_runner, so it never got the
`MOBE_OWNER=e2e` that every other isolated daemon gets.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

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


def test_outbound_daemon_home_gets_the_isolation_owner(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MOBE_OWNER", "developer-real-identity")
    monkeypatch.setenv("MOBE_ZENOH_CONNECT", "tcp/should-be-scrubbed:7447")
    monkeypatch.setenv("MOBE_WORKER_ACTOR", "agent:prod:node:worker")
    monkeypatch.setenv("MOBE_WORKER_SESSION_REF", "production-session")
    runner = load_runner()
    root = tmp_path / "outbound-daemon"
    environment = runner.outbound_daemon_environment(root / "home", root / "state")
    assert environment["MOBE_OWNER"] == "e2e"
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
    _, environment, _ = runner.prepare_outbound_daemon(tmp_path, chat_id="fixture-chat")
    commands = [args[2:] for args, _ in calls]
    [init_environment] = [env for args, env in calls if args[2:3] == ("init",)]
    assert (Path(init_environment["PATH"].split(os.pathsep)[0]) / "codex").is_file()
    [create] = [command for command in commands if command[:2] == ("agent", "create")]
    assert create[create.index("--name") + 1] == runner.OUTBOUND_SENDER
    personality = Path(create[create.index("--config") + 1])
    assert (personality / "native" / "codex" / "config.toml").is_file()
    [start] = [command for command in commands if command[:2] == ("agent", "start")]
    assert start[2] == "codex" and "--headless" in start
    assert start[start.index("--name") + 1] == runner.OUTBOUND_SENDER
    cwd = Path(start[start.index("--cwd") + 1])
    assert cwd == (tmp_path / "outbound-workspace").resolve()
    assert not root.is_relative_to(cwd)
    assert commands.index(create) < commands.index(start)
    assert environment["MOBE_WORKER_ACTOR"] == uri
    assert environment["MOBE_WORKER_SESSION_REF"] == "minted-ref"
    [applied] = [command for command in commands if command[:3] == ("agent", "cell", "apply")]
    assert applied[applied.index("--expected-revision") + 1] == "3"
    assert environment["E2E_OUTBOUND_USER_TARGET"] == "user:e2e"
    config = json.loads((root / "home" / "channels.json").read_text())
    assert config["gateways"][0]["defaultRoute"] == "e2e-outbound-file"
