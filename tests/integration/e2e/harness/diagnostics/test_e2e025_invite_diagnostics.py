"""Exercise E2E-025's subprocess verdicts and public diagnostics."""

from __future__ import annotations

import contextlib
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import mobe.identity
from mobe.kernel import RequestPortError, ipc_errors

SCENARIO = Path(__file__).resolve().parents[5] / "contract/e2e/run-tailcat-org-invite-join.py"
SENSITIVE_MARKER = "synthetic-private-diagnostic-marker"


@pytest.fixture(scope="module")
def scenario() -> dict[str, Any]:
    return runpy.run_path(str(SCENARIO))


@pytest.mark.parametrize("action", ["invite", "join"])
@pytest.mark.parametrize("exit_code", [0, 1])
def test_success_requires_both_zero_exit_and_success_payload(
    scenario, monkeypatch, tmp_path, action, exit_code,
) -> None:
    daemon = scenario["IsolatedDaemon"](Path(sys.executable), tmp_path, "test-node")
    payload = {"ok": True}
    monkeypatch.setattr(
        subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], exit_code, json.dumps(payload), ""),
    )
    command = scenario["_invite_command"]
    if exit_code == 0:
        assert command(daemon, action) == payload
    else:
        with pytest.raises(AssertionError, match=rf"^org {action}: command exited with status 1$"):
            command(daemon, action)


@pytest.mark.parametrize(
    ("exit_code", "code", "diagnostic"),
    [
        (1, "AUTHORITY_UNREACHABLE", "AUTHORITY_UNREACHABLE"),
        (1, SENSITIVE_MARKER, "unclassified failure"),
        (1, [SENSITIVE_MARKER], "unclassified failure"),
        (2, "IPC_TIMEOUT", "IPC_TIMEOUT"),
    ],
)
def test_command_reports_only_public_codes(
    scenario, monkeypatch, tmp_path, exit_code, code, diagnostic,
) -> None:
    daemon = scenario["IsolatedDaemon"](Path(sys.executable), tmp_path, "test-node")
    payload = {"ok": False, "code": code, "error": SENSITIVE_MARKER, "data": SENSITIVE_MARKER}
    monkeypatch.setattr(
        subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            [], exit_code, json.dumps(payload), SENSITIVE_MARKER,
        ),
    )
    with pytest.raises(AssertionError) as failed:
        scenario["_invite_command"](daemon, "join", "-", link=SENSITIVE_MARKER)
    assert str(failed.value) == f"org join: {diagnostic}"


def test_invite_command_handles_transient_exception(scenario, monkeypatch, tmp_path) -> None:
    daemon = scenario["IsolatedDaemon"](Path(sys.executable), tmp_path, "test-node")

    def fail(*args, **kwargs):
        raise ipc_errors.IpcTimeoutError(SENSITIVE_MARKER)

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(AssertionError) as failed:
        scenario["_invite_command"](daemon, "join", "-", link=SENSITIVE_MARKER)
    assert str(failed.value) == "org join: IPC_TIMEOUT"


@pytest.mark.parametrize(
    ("code", "diagnostic"),
    [("ORG_ACTION_NOT_AUTHORIZED", "ORG_ACTION_NOT_AUTHORIZED"),
     (SENSITIVE_MARKER, "unclassified failure")],
)
def test_org_state_read_uses_its_own_error_declarations(
    scenario, monkeypatch, tmp_path, code, diagnostic,
) -> None:
    daemon = scenario["IsolatedDaemon"](Path(sys.executable), tmp_path, "test-node")

    def fail(method, params, *, socket_path, timeout):
        assert method == "org.network"
        assert socket_path == tmp_path / "state/daemon.sock"
        raise RequestPortError(code, SENSITIVE_MARKER, {"message": SENSITIVE_MARKER})

    monkeypatch.setitem(scenario["_org_request"].__globals__, "daemon_request_once", fail)
    with pytest.raises(AssertionError) as failed:
        scenario["_org_request"](daemon, "org.network", {"org": "group-test"})
    assert str(failed.value) == f"org.network: {diagnostic}"


def test_transient_at_entrypoint_emits_single_safe_failure_line(tmp_path: Path) -> None:
    program = """
import runpy
import signal
import subprocess
import sys
from pathlib import Path

script, marker, root = sys.argv[1:]
del sys.argv[1:]
sys.path.insert(0, str(Path(script).parent))
import _daemon_runner
import _org_network_membership_auth as auth
from types import SimpleNamespace
auth.load_verified_invite_accounts = lambda env: SimpleNamespace(require_reachable=lambda: None)


def fail():
    daemon = _daemon_runner.IsolatedDaemon(Path(sys.executable), Path(root), 'test-node')
    subprocess.run = lambda *args, **kwargs: subprocess.CompletedProcess(
        [], 2, '{"ok":false,"code":"IPC_TIMEOUT"}', marker,
    )
    daemon.command('org', 'create', 'group-test', '--json')
    raise AssertionError('transient fixture did not fail')


_daemon_runner.mobe_executable = fail
signal.SIGALRM = getattr(signal, 'SIGALRM', 0)
signal.signal = lambda *args: None
signal.alarm = lambda *args: None
runpy.run_path(script, run_name='__main__')
"""
    completed = subprocess.run(
        [sys.executable, "-c", program, str(SCENARIO), SENSITIVE_MARKER, str(tmp_path)],
        env={**os.environ, "MOBE_TAILCAT_BINARY": sys.executable,
             "MOBE_TAILCAT_LABRELAY": sys.executable},
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert completed.returncode == 1
    assert completed.stdout.strip() == "RESULT FAIL E2E-025 tailcat-org-invite-join scenario: IPC_TIMEOUT"
    assert completed.stderr == ""


INVITE_LINK = "mobe://join#v4.synthetic-invite-secret"


def _completed(exit_code: int, stdout: str, stderr: str):
    return lambda *args, **kwargs: subprocess.CompletedProcess([], exit_code, stdout, stderr)


@pytest.mark.parametrize(
    ("exit_code", "stdout", "diagnostic"),
    [
        (1, '{"ok": false, "code": "INVITE_CONSUMED"}', "INVITE_CONSUMED"),
        (1, "not json", "no structured result"),
        (1, "[]", "no structured result"),
        (1, '{"ok": true}', "command exited with status 1"),
        (1, json.dumps({"ok": False, "code": SENSITIVE_MARKER}), "unclassified failure"),
        (0, json.dumps({"ok": False, "code": "AUTHORITY_UNREACHABLE"}), "AUTHORITY_UNREACHABLE"),
    ],
)
def test_failed_join_reports_only_the_public_refusal(
    scenario, monkeypatch, tmp_path, capsys, exit_code, stdout, diagnostic,
) -> None:
    daemon = scenario["IsolatedDaemon"](Path(sys.executable), tmp_path, "test-node")
    stderr = "x" * 3000 + f"\njoin of {INVITE_LINK} failed: {SENSITIVE_MARKER}\n"
    monkeypatch.setattr(subprocess, "run", _completed(exit_code, stdout, stderr))
    with pytest.raises(AssertionError) as failed:
        scenario["_invite_command"](daemon, "join", "-", link=INVITE_LINK)
    assert str(failed.value) == f"org join: {diagnostic}"
    assert capsys.readouterr() == ("", "")


def test_failed_invite_keeps_raw_stderr_private(scenario, monkeypatch, tmp_path, capsys) -> None:
    daemon = scenario["IsolatedDaemon"](Path(sys.executable), tmp_path, "test-node")
    monkeypatch.setattr(subprocess, "run", _completed(1, '{"ok": false}', "invite refused\n"))
    with pytest.raises(AssertionError, match=r"^org invite: unclassified failure$"):
        scenario["_invite_command"](daemon, "invite", "group-test")
    assert capsys.readouterr() == ("", "")


def test_successful_join_keeps_the_runner_stderr_empty(scenario, monkeypatch, tmp_path, capsys) -> None:
    daemon = scenario["IsolatedDaemon"](Path(sys.executable), tmp_path, "test-node")
    monkeypatch.setattr(subprocess, "run", _completed(0, '{"ok": true}', f"progress {INVITE_LINK}\n"))
    assert scenario["_invite_command"](daemon, "join", "-", link=INVITE_LINK) == {"ok": True}
    assert capsys.readouterr() == ("", "")


class _FakeDaemon:
    def __init__(self, executable: Path, root: Path, node_id: str, **_: object) -> None:
        self.executable, self.root, self.node_id, self.env = executable, root, node_id, {}

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def wait_stopped(self) -> None:
        return None

    def command(self, *args: str, **_: object) -> dict[str, Any]:
        assert args[:2] == ("org", "create")
        space_id = args[args.index("--space-id") + 1]
        return {"ok": True, "org": f"group-{space_id}", "name": args[2], "devicePublished": True,
                "spaceId": space_id, "aclSpaceId": "acl"}


def test_consumed_replay_returns_only_the_evidence_code(scenario, monkeypatch, tmp_path, capsys):
    replay = scenario["_verify_consumed_on_another_device"]
    monkeypatch.setitem(replay.__globals__, "IsolatedDaemon", _FakeDaemon)
    monkeypatch.setitem(replay.__globals__, "free_tcp_endpoint", lambda: "tcp/127.0.0.1:1")
    monkeypatch.setitem(replay.__globals__, "_read_address", lambda daemon: "address")
    monkeypatch.setattr(subprocess, "run", _completed(1, '{"ok": false, "code": "INVITE_CONSUMED"}', SENSITIVE_MARKER))
    signed_in = []
    accounts = SimpleNamespace(login=lambda daemon, index, *a, **kw: signed_in.append(index))
    assert replay(tmp_path, Path(sys.executable), "sidecar", {}, INVITE_LINK, accounts, set()) == "INVITE_CONSUMED"
    assert signed_in == [2]
    assert capsys.readouterr() == ("", "")


def test_join_failure_keeps_result_line_and_evidence_public(
    scenario, monkeypatch, tmp_path, capsys,
) -> None:
    run_globals = scenario["_run"].__globals__
    artifacts = tmp_path / "artifacts"
    fakes = {
        "IsolatedDaemon": _FakeDaemon,
        "mobe_executable": lambda: Path(sys.executable),
        "free_tcp_endpoint": lambda: "tcp/127.0.0.1:1",
        "_start_labrelay": lambda path: (None, {"host": "127.0.0.1", "derpPort": 1, "stunPort": 2}),
        "_stop_labrelay": lambda proc: None,
        "short_temp_root": lambda: tmp_path,
        "scenario_tempdir": lambda name, directory: contextlib.nullcontext(tmp_path / "root"),
        "_configure_tailcat": lambda daemon, **kwargs: None,
        "_read_address": lambda daemon: "address",
        "_org_request": lambda daemon, method, params: {"orgs": []},
        "artifacts_root": lambda: artifacts,
    }
    fakes["load_verified_invite_accounts"] = lambda env: SimpleNamespace(
        accounts=(), require_reachable=lambda: None,
        login=lambda daemon, index, *args, **kwargs: SimpleNamespace(owner=("alice", "bob")[index]),
    )
    for name, value in fakes.items():
        monkeypatch.setitem(run_globals, name, value)
    monkeypatch.setattr(
        mobe.identity, "read_device_record",
        lambda home: SimpleNamespace(client_public="c", server_public="s", owner="bob", device_id="b"),
    )

    def cli(argv, **kwargs):
        if "invite" in argv:
            assert "--verify-account" in argv
            return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "link": INVITE_LINK}), "")
        assert kwargs["input"] == INVITE_LINK
        payload = json.dumps({"ok": False, "code": SENSITIVE_MARKER, "error": INVITE_LINK})
        return subprocess.CompletedProcess(argv, 1, payload, f"{INVITE_LINK} {SENSITIVE_MARKER}\n")

    monkeypatch.setattr(subprocess, "run", cli)
    monkeypatch.setattr(sys, "argv", ["run-tailcat-org-invite-join.py"])
    for name in ("MOBE_TAILCAT_BINARY", "MOBE_TAILCAT_LABRELAY"):
        monkeypatch.setenv(name, sys.executable)
    assert scenario["_entrypoint"]() == 1
    captured = capsys.readouterr()
    result_lines = [line for line in captured.out.splitlines() if line.startswith("RESULT ")]
    assert result_lines[-1] == "RESULT FAIL E2E-025 tailcat-org-invite-join org join: unclassified failure"
    evidence = [path.read_text(encoding="utf-8") for path in artifacts.glob("e2e-025-evidence-*.json")]
    assert len(evidence) == 1
    for public in (captured.out, evidence[0]):
        assert SENSITIVE_MARKER not in public and INVITE_LINK not in public
    assert captured.err == ""
