# Decision (#2464, 2026-12-25): a private hc outlives its daemon by design, so a scenario must end the one it caused.
# These cases run the fake core as its own process, because the point is that a process is really gone.
"""``end_private_hc`` ends the hc of its own test and no other."""

from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.terminals import HolderInfo, installed_hc_executable, load_bundled_hc_lock
from mobe.kernel import hc_core_socket_path
from tests.daemon.terminals.fake_hc.core import fake_core_pid, install_fake_hc

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "contract" / "e2e"))

import _terminal_agents as agents  # noqa: E402

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the fake hc needs POSIX scripts")


@pytest.fixture
def core():
    folder = tempfile.TemporaryDirectory(prefix="he-", dir="/tmp")
    home = Path(folder.name).resolve() / "t" / "home"
    home.mkdir(parents=True, mode=0o700)
    install_fake_hc(home)
    endpoint = hc_core_socket_path(home)
    endpoint.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    program = installed_hc_executable(load_bundled_hc_lock().version, home)
    process = subprocess.Popen([str(program), "server", "start"], env={**os.environ, "HC_SOCKET": str(endpoint)})
    try:
        deadline = time.monotonic() + 30
        while fake_core_pid(home) is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert fake_core_pid(home) == process.pid
        yield home, process
    finally:
        process.terminate()
        process.wait(timeout=10)
        folder.cleanup()


def daemon_of(home: Path, root: Path) -> SimpleNamespace:
    return SimpleNamespace(root=root, env={"MOBE_HOME": str(home)})


def test_the_hc_of_the_test_is_gone_afterwards(core) -> None:
    home, process = core
    agents.end_private_hc(daemon_of(home, home.parent))
    assert process.wait(timeout=5) == 0
    agents.end_private_hc(daemon_of(home, home.parent))


def test_an_hc_outside_the_folder_of_the_test_is_left_alone(core, tmp_path: Path) -> None:
    home, process = core
    with pytest.raises(AssertionError, match="outside the folder"):
        agents.end_private_hc(daemon_of(home, tmp_path))
    assert process.poll() is None


def test_an_hc_that_does_not_end_is_an_error(core, monkeypatch: pytest.MonkeyPatch) -> None:
    home, process = core
    monkeypatch.setattr(agents, "HC_END_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(agents.os, "kill", lambda *_: None)
    with pytest.raises(AssertionError, match="did not end"):
        agents.end_private_hc(daemon_of(home, home.parent))
    assert process.poll() is None


def answering(monkeypatch: pytest.MonkeyPatch, **changes: object) -> None:
    """Let the hc answer its status with *changes*, such as another process number."""

    from mobe.core.app.terminals import HcClient

    status = HcClient.server_status
    monkeypatch.setattr(HcClient, "server_status", lambda client: replace(status(client), **changes))


def test_an_hc_that_names_another_process_is_left_alone(core, monkeypatch: pytest.MonkeyPatch) -> None:
    home, process = core
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as other:
        try:
            answering(monkeypatch, pid=other.pid)
            with pytest.raises(AssertionError, match="left an hc alone: it names process"):
                agents.end_private_hc(daemon_of(home, home.parent))
            assert process.poll() is None and other.poll() is None
        finally:
            other.kill()


def test_a_holder_of_another_socket_is_left_alone(core, monkeypatch: pytest.MonkeyPatch) -> None:
    home, process = core
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as other:
        try:
            holder = HolderInfo(pid=other.pid, instance="x", current=True, terminals=0)
            answering(monkeypatch, holders=(holder,))
            with pytest.raises(AssertionError, match="holders are not for its socket"):
                agents.end_private_hc(daemon_of(home, home.parent))
            assert process.poll() is None and other.poll() is None
        finally:
            other.kill()


def test_a_failed_scenario_still_ends_its_hc_and_keeps_its_reason(
    core, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home, process = core
    daemon = daemon_of(home, home.parent)

    def broken() -> None:
        raise RuntimeError("the daemon did not stop")

    daemon.stop, daemon.wait_stopped = broken, lambda: None
    with pytest.raises(ValueError, match="the real reason"), agents.stopped_afterwards(daemon):
        raise ValueError("the real reason")
    assert process.wait(timeout=5) == 0
    assert "RESULT FAIL teardown RuntimeError: the daemon did not stop" in capsys.readouterr().out
