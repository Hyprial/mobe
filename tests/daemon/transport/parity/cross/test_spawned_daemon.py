"""A daemon that a test starts runs the transport the test run asks for.

Decision record (#2155, 2026-12-25):
- The helpers that start a daemon drop every ``MOBE_*`` variable first. They
  dropped ``MOBE_TRANSPORT_IMPL`` too, so a run with ``rust`` tested a daemon
  with the default transport and passed. They now keep that one variable.
- The answer is what the daemon says about itself, not the environment that
  the helper built.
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


def test_the_cli_daemon_runs_the_chosen_transport(chosen: str) -> None:
    root = Path(tempfile.mkdtemp(prefix="sd-", dir=mobe_test_tmp_root()))
    try:
        process, log = start_daemon(root, environment(root))
        try:
            assert _running(root / "state" / "daemon.sock") == chosen
        finally:
            log.close()
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_the_http_daemon_runs_the_chosen_transport(chosen: str, isolation, daemon) -> None:
    assert _running(isolation.socket_path) == chosen


def test_the_other_helpers_keep_the_choice(chosen: str, tmp_path: Path) -> None:
    built = {
        "attach": attach_environment(tmp_path / "attach"),
        "guard": guard_environment(tmp_path / "guard" / "home", tmp_path / "guard" / "state", "n"),
        "profile": profile_environment(
            tmp_path / "profile" / "home", tmp_path / "profile" / "state", tmp_path / "uv", "n"
        ),
    }

    assert {name: env.get(SWITCH) for name, env in built.items()} == dict.fromkeys(built, chosen)
