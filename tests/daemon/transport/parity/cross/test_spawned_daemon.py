"""A daemon that a test starts runs the transport the test run asks for.

Decision record (#2155, 2026-12-25):
- The helpers that start a daemon drop every ``MOBE_*`` variable first. They
  dropped ``MOBE_TRANSPORT_IMPL`` too, so a run with ``rust`` tested a daemon
  with the default transport and passed. They now keep that one variable.
- Two helpers are checked by asking a running daemon which transport it uses.
  The other helpers are checked only by inspecting the environments they build.
- CLI daemon cleanup stops the process before closing its log. A forced kill
  is reported during teardown so an earlier test failure stays visible.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

from tests.daemon.home.guard.support import _daemon_environment as guard_environment
from tests.integration.cli.attach.test_attach_cli_e2e import _environment as attach_environment
from tests.integration.cli.isolated_daemon import environment, ipc, start_daemon
from tests.integration.profiles.homes.test_profile_two_homes import _daemon_environment as profile_environment
from tests.integration.request_http.conftest import daemon as daemon, isolation as isolation
from tests.integration.request_http.onboarding.gui_home.test_ready_home import _isolated_env_for
from tests.support.runtime._tmp import mobe_test_tmp_root

SWITCH = "MOBE_TRANSPORT_IMPL"


@pytest.fixture(autouse=True)
def chosen(impl: str, monkeypatch: pytest.MonkeyPatch, _implementation_comes_only_from_the_parameter) -> str:
    """The run asks for ``impl``, as a run of the whole suite does."""

    monkeypatch.setenv(SWITCH, impl)
    return impl


def _running(socket_path: Path) -> str:
    answer = ipc(socket_path, "ps", {})
    return str(answer["result"]["zenoh"]["transport"]["impl"])


def _stop_cli_daemon(process: subprocess.Popen[str]) -> None:
    process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired as error:
        process.kill()
        process.wait(timeout=10)
        raise AssertionError("CLI daemon did not stop within 30 seconds and had to be killed") from error


def test_the_cli_daemon_runs_the_chosen_transport(chosen: str, request: pytest.FixtureRequest) -> None:
    root = Path(tempfile.mkdtemp(prefix="sd-", dir=mobe_test_tmp_root()))
    request.addfinalizer(lambda: shutil.rmtree(root, ignore_errors=True))
    process, log = start_daemon(root, environment(root))
    request.addfinalizer(log.close)
    request.addfinalizer(lambda: _stop_cli_daemon(process))
    assert _running(root / "state" / "daemon.sock") == chosen


def test_the_http_daemon_runs_the_chosen_transport(chosen: str, isolation, daemon) -> None:
    assert _running(isolation.socket_path) == chosen


def test_the_other_helpers_keep_the_choice(chosen: str, tmp_path: Path) -> None:
    ready_home_root = tmp_path / "ready-home"
    built = {
        "attach": attach_environment(tmp_path / "attach"),
        "guard": guard_environment(tmp_path / "guard" / "home", tmp_path / "guard" / "state", "n"),
        "profile": profile_environment(
            tmp_path / "profile" / "home", tmp_path / "profile" / "state", tmp_path / "uv", "n"
        ),
        "ready-home": _isolated_env_for(
            ready_home_root, ready_home_root / "home", ready_home_root / "state", ready_home_root / "user"
        ),
    }

    assert {name: env.get(SWITCH) for name, env in built.items()} == dict.fromkeys(built, chosen)
