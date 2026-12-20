"""The bootstrap wire host as a real process: reachable, stoppable, lock-releasing.

Decision: daemon-first-z1-process-tests-20261115.  The process is launched by the
test through ``wire_process_entry.py`` in an isolated root (own ``HOME``, no
owner override, loopback-only network) and never touches an ambient home,
service unit or production daemon.
"""

from __future__ import annotations

import json
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from mobe.core.app.application.onboarding.bootstrap.wire import BootstrapWireHost
from mobe.kernel import daemon_request_once, ipc_errors

from tests.support.runtime.environment import isolated_environment
from wire_support import BUSY, OwnerlessHome

ENTRY = Path(__file__).with_name("wire_process_entry.py")


def _launch(root: OwnerlessHome) -> subprocess.Popen:
    environment = isolated_environment(root.root)
    environment.pop("MOBE_OWNER", None)
    environment["MOBE_HOME"] = str(root.home)
    environment["HARNESS_STATE_DIR"] = str(root.state)
    environment["HTTPS_PROXY"] = "http://ambient.example:3128"
    process = subprocess.Popen(
        [sys.executable, str(ENTRY), str(root.home), str(root.state)],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    ready, _, _ = select.select([process.stdout], [], [], 60)
    line = process.stdout.readline() if ready else ""
    if line.strip() != "READY":
        process.kill()
        _, error = process.communicate(timeout=10)
        pytest.fail(f"entry did not become ready: {line!r} {error}")
    return process


def _finish(process: subprocess.Popen) -> tuple[int, str]:
    try:
        output, _ = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=10)
    return process.returncode, output


@pytest.fixture
def root(monkeypatch):
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    home = OwnerlessHome()
    try:
        yield home
    finally:
        home.cleanup()


def test_the_process_answers_over_its_socket_and_stops_on_shutdown(root):
    process = _launch(root)
    try:
        ping = daemon_request_once("ping", socket_path=root.socket, timeout=10)
        assert ping["phase"] == "bootstrap"
        assert ping["pid"] == process.pid
        with pytest.raises(Exception) as refused:
            daemon_request_once("agent.list", {}, socket_path=root.socket, timeout=10)
        assert getattr(refused.value, "code", None) == "ACCOUNT_REQUIRED"
        with pytest.raises(Exception) as unknown:
            daemon_request_once("no.such.method", {}, socket_path=root.socket, timeout=10)
        assert getattr(unknown.value, "code", None) == ipc_errors.METHOD_NOT_FOUND
        stopped = daemon_request_once("shutdown", socket_path=root.socket, timeout=10)
        assert stopped["pid"] == process.pid
    finally:
        code, output = _finish(process)
    assert code == 0
    assert "OUTCOME stop" in output
    assert not root.socket.exists()
    assert not (root.state / "bootstrap.json").exists()
    reopened = BootstrapWireHost.open(root.home, state_dir=root.state)
    reopened.close()


def test_sigterm_stops_the_process_and_frees_the_home(root):
    process = _launch(root)
    try:
        with pytest.raises(BUSY):
            BootstrapWireHost.open(root.home, state_dir=root.state)
        process.send_signal(signal.SIGTERM)
    finally:
        code, output = _finish(process)
    assert code == 0
    assert "OUTCOME stop" in output
    deadline = time.monotonic() + 10
    while root.socket.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not root.socket.exists()
    again = BootstrapWireHost.open(root.home, state_dir=root.state)
    again.close()


def test_local_operator_can_set_proxy_before_login_and_read_after_restart(root):
    def ask(method, params=None):
        return daemon_request_once(method, params or {}, socket_path=root.socket, timeout=10)

    process = _launch(root)
    try:
        initial = ask("daemon.proxy.get")
        assert initial == {"mode": "auto", "revision": 0, "source": "environment", "noProxy": []}
        change = {
            "expectedRevision": 0, "mode": "custom",
            "endpoint": "http://localhost:3128", "noProxy": [".example.org"],
        }
        saved = ask("daemon.proxy.set", change)
        assert saved == {
            "mode": "custom", "revision": 1, "endpoint": "http://localhost:3128",
            "source": "custom", "noProxy": [".example.org"],
        }
        with pytest.raises(Exception) as conflict:
            ask("daemon.proxy.set", change)
        assert getattr(conflict.value, "code", None) == "PROXY_REVISION_CONFLICT"
        assert ask("daemon.proxy.get") == saved
        with pytest.raises(Exception) as isolated:
            ask("daemon.proxy.test", {"expectedRevision": 0})
        assert getattr(isolated.value, "code", None) == ipc_errors.SERVICE_UNAVAILABLE
        assert ask("ping")["phase"] == "bootstrap"
    finally:
        process.send_signal(signal.SIGTERM)
        _finish(process)
    again = _launch(root)
    try:
        assert ask("daemon.proxy.get") == saved
        assert ask("daemon.proxy.set", {"mode": "off", "noProxy": [], "expectedRevision": 1}) == {
            "mode": "off", "revision": 2, "source": "direct", "noProxy": [],
        }
    finally:
        again.send_signal(signal.SIGTERM)
        _finish(again)


def test_proxy_cli_on_bootstrap_socket(root):
    env = isolated_environment(root.root)
    env.pop("MOBE_OWNER", None)
    env.update(MOBE_HOME=str(root.home), HARNESS_STATE_DIR=str(root.state))

    def cli(*args, stdin="", code=0):
        result = subprocess.run(
            [sys.executable, "-m", "mobe.cli", "daemon", "proxy", *args, "--json"],
            env=env, input=stdin, capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == code, result.stdout
        assert "ambient.example" not in result.stdout
        return json.loads(result.stdout)

    process = _launch(root)
    try:
        assert cli("show")["source"] == "environment"
        custom = ("set", "custom", "--stdin", "--no-proxy", ".EXAMPLE.org", "--no-proxy", ".example.org")
        result = cli(*custom, stdin=" HTTP://LocalHost:3128/ \n")
        assert result["revision"] == 1
        assert result["endpoint"] == "http://localhost:3128"
        assert result["noProxy"] == [".example.org"]
        assert cli(*custom, "--expected-revision", "1", stdin="http://localhost:3128") == result
        refused = cli(*custom, stdin="http://invalid@example.test:3128", code=1)
        assert refused["code"] == "INVALID_ARGUMENT"
        assert "invalid@example.test" not in str(refused)
        assert cli("show") == result
        isolated = cli("test", "--expected-revision", "0", code=1)
        assert isolated["code"] == "SERVICE_UNAVAILABLE"
        assert "endpoint" not in isolated
        stale = cli("set", "off", "--expected-revision", "0", code=1)
        assert stale["code"] == "PROXY_REVISION_CONFLICT"
        assert cli("reset") == {
            "ok": True, "mode": "auto", "revision": 2, "source": "environment", "noProxy": [],
        }
    finally:
        process.send_signal(signal.SIGTERM)
        _finish(process)
