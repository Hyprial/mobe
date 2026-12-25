# The installers cannot see whether they update a running mobe unless they ask.
# A home directory means mobe has been set up before, even when the command
# itself was lost, so init and login are not suggested again.  On macOS and
# Linux the daemon keeps running the replaced version; on Windows it is stopped
# before the update, so there is no old daemon left to report.
"""Real-uv tests for the last lines the installers print."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
from time import monotonic

import pytest

from tests.tooling.release.install.interrupted.test_keeps_old_mobe import (
    NEW,
    OLD,
    ROOT,
    WINDOWS,
    _install,
    env,
    installed,
    site,
)

__all__ = ["env", "installed", "site"]

FIRST = 'Next: run "mobe init", then "mobe login".'
RESTART = "run: mobe daemon restart"
INTERRUPTS = "This briefly interrupts agents that are working."


def _daemon(env: dict[str, str], **daemon: object) -> dict[str, str]:
    return {**env, "TEST_DAEMON_STATUS": json.dumps({"ok": True, "daemon": daemon})}


@pytest.fixture
def used(installed: dict[str, str]) -> dict[str, str]:
    (Path(installed["HOME"]) / ".mobe").mkdir()
    return installed


def test_a_first_install_says_how_to_set_mobe_up(env: dict[str, str], site: object) -> None:
    site.offer(NEW)
    result = _install(env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.rstrip().endswith(FIRST)


def test_an_installed_mobe_that_was_never_set_up_gets_the_same_hint(installed: dict[str, str]) -> None:
    result = _install(_daemon(installed, running=True, version=OLD))
    assert result.returncode == 0, result.stderr
    assert result.stdout.rstrip().endswith(FIRST)
    assert RESTART not in result.stdout


def test_an_update_does_not_ask_for_setup_again(used: dict[str, str]) -> None:
    result = _install(_daemon(used, running=False))
    assert result.returncode == 0, result.stderr
    assert f"Installed mobe {NEW}" in result.stdout
    assert FIRST not in result.stdout
    assert RESTART not in result.stdout


def test_a_home_chosen_by_the_user_counts(installed: dict[str, str], tmp_path: Path) -> None:
    home = tmp_path / "elsewhere"
    home.mkdir()
    result = _install(_daemon({**installed, "MOBE_HOME": str(home)}, running=False))
    assert result.returncode == 0, result.stderr
    assert FIRST not in result.stdout


@pytest.mark.skipif(WINDOWS, reason="install.ps1 stops the daemon before the update")
@pytest.mark.parametrize("daemon", [{"version": OLD}, {"phase": "bootstrap"}], ids=["signed-in", "signed-out"])
def test_a_daemon_on_the_old_version_is_reported(used: dict[str, str], daemon: dict[str, str]) -> None:
    result = _install(_daemon(used, running=True, **daemon))
    assert result.returncode == 0, result.stderr
    assert RESTART in result.stdout
    assert INTERRUPTS in result.stdout
    told = f"daemon is still running version {OLD}." if "version" in daemon else "daemon may still be running the previous version."
    assert told in result.stdout


@pytest.mark.skipif(WINDOWS, reason="install.ps1 stops the daemon before the update")
def test_a_status_command_that_hangs_does_not_hold_the_update(used: dict[str, str]) -> None:
    started = monotonic()
    result = _install({**used, "TEST_DAEMON_STATUS": "hang"})
    assert result.returncode == 0, result.stderr
    assert monotonic() - started < 40
    assert f"Installed mobe {NEW}" in result.stdout
    assert RESTART not in result.stdout


@pytest.mark.skipif(WINDOWS, reason="HOME is a Unix variable")
def test_an_update_without_the_home_variable_succeeds(installed: dict[str, str]) -> None:
    result = _install({name: value for name, value in installed.items() if name != "HOME"})
    assert result.returncode == 0, result.stderr
    assert f"Installed mobe {NEW}" in result.stdout


@pytest.mark.skipif(WINDOWS, reason="install.ps1 stops the daemon before the update")
def test_a_daemon_on_the_new_version_is_not_reported(used: dict[str, str]) -> None:
    result = _install(_daemon(used, running=True, version=NEW))
    assert result.returncode == 0, result.stderr
    assert RESTART not in result.stdout


@pytest.mark.skipif(WINDOWS, reason="install.ps1 stops the daemon before the update")
@pytest.mark.parametrize("answer", ["", "not json", "[]", '{"ok": false}', '{"daemon": null}'])
def test_an_unreadable_answer_does_not_fail_the_update(used: dict[str, str], answer: str) -> None:
    result = _install({**used, "TEST_DAEMON_STATUS": answer})
    assert result.returncode == 0, result.stderr
    assert RESTART not in result.stdout
    assert "Traceback" not in result.stderr


@pytest.mark.skipif(WINDOWS, reason="install.ps1 stops the daemon before the update")
def test_the_question_does_not_eat_a_piped_script(used: dict[str, str]) -> None:
    script = (ROOT / "install.sh").read_text() + "printf 'read to the end\\n'\n"
    result = subprocess.run(["sh"], input=script, env=_daemon(used, running=True, version=OLD),
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert RESTART in result.stdout
    assert result.stdout.endswith("read to the end\n")
