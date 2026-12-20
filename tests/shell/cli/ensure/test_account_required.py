"""``ACCOUNT_REQUIRED`` is the daemon's answer; the CLI adds the next step only (Z-4).

Decision: daemon-first-z4-account-required-20261117.  Nothing is translated and
no ping is sent: a ``METHOD_NOT_FOUND`` stays ``METHOD_NOT_FOUND``.
Issue #1453 (2026-12-20): a ``METHOD_NOT_FOUND`` costs one bounded ``ping``;
when that daemon's version differs from this CLI's, the same code carries the
skew and ``mobe daemon restart``. Any other probe answer leaves it untouched.
"""

from __future__ import annotations

import json

import pytest
import typer

from mobe import __version__
from mobe.kernel import ipc_errors
from mobe.cli.commands.common import support

from .conftest import refusal

DAEMON_TEXT = "this daemon has no account yet; sign in first"
WIRE_DATA = {"reason": "ACCOUNT_REQUIRED", "phase": "bootstrap", "method": "agent.list"}


def _failure(env, capsys, method="agent.list", **kwargs):
    with pytest.raises(typer.Exit):
        support._execute(lambda: env.services.runtime.request(method), json_output=True, **kwargs)
    return json.loads(capsys.readouterr().out)


def test_the_daemons_answer_keeps_its_text_and_gains_the_next_step(ensure_env, capsys):
    ensure_env.script = [refusal("ACCOUNT_REQUIRED", DAEMON_TEXT, dict(WIRE_DATA))]

    payload = _failure(ensure_env, capsys)

    assert payload["code"] == "ACCOUNT_REQUIRED" and payload["error"] == DAEMON_TEXT
    assert payload["data"] == {**WIRE_DATA, "nextSteps": ["mobe login"]}
    assert ensure_env.requests == ["agent.list"]


def test_other_refusals_are_untouched_and_cost_no_ping(ensure_env, capsys):
    ensure_env.script = [refusal(ipc_errors.CALLER_NOT_AUTHORIZED, "daemon text")]

    payload = _failure(ensure_env, capsys)

    assert payload["code"] == ipc_errors.CALLER_NOT_AUTHORIZED
    assert payload["error"] == "daemon text" and "data" not in payload
    assert ensure_env.requests == ["agent.list"]


@pytest.mark.parametrize(
    "probe",
    [{"version": __version__}, {"running": True}, ipc_errors.IpcTimeoutError("slow")],
    ids=["same-version", "no-version", "probe-fails"],
)
def test_an_unknown_method_from_a_same_version_daemon_stays_untouched(ensure_env, capsys, probe):
    ensure_env.script = [refusal(ipc_errors.METHOD_NOT_FOUND, "daemon text"), probe]

    payload = _failure(ensure_env, capsys)

    assert payload["code"] == ipc_errors.METHOD_NOT_FOUND
    assert payload["error"] == "daemon text" and "data" not in payload
    assert ensure_env.requests == ["agent.list", "ping"]


def test_an_unknown_method_from_an_older_daemon_names_the_skew_and_the_fix(ensure_env, capsys):
    """Issue #1453: a 0.5.6.1 daemon under a 0.5.6.2 CLI answered
    `unknown daemon method autoupdate.configure` and nothing more."""

    text = "unknown daemon method autoupdate.configure"
    ensure_env.script = [refusal(ipc_errors.METHOD_NOT_FOUND, text), {"version": "0.0.1"}]

    payload = _failure(ensure_env, capsys, method="autoupdate.configure")

    assert payload["code"] == ipc_errors.METHOD_NOT_FOUND
    assert payload["error"].startswith(text)
    assert "0.0.1" in payload["error"] and __version__ in payload["error"]
    assert "`mobe daemon restart`" in payload["error"]
    assert payload["data"] == {
        "daemonVersion": "0.0.1",
        "cliVersion": __version__,
        "nextSteps": ["mobe daemon restart"],
    }
    assert ensure_env.requests == ["autoupdate.configure", "ping"]


def test_an_unknown_ping_is_never_probed_again(ensure_env, capsys):
    ensure_env.script = [refusal(ipc_errors.METHOD_NOT_FOUND, "unknown daemon method ping")]

    payload = _failure(ensure_env, capsys, method="ping")

    assert payload["error"] == "unknown daemon method ping"
    assert ensure_env.requests == ["ping"]


def test_ensure_daemon_false_sees_the_original_answer(ensure_env, capsys):
    ensure_env.script = [refusal("ACCOUNT_REQUIRED", DAEMON_TEXT, dict(WIRE_DATA))]

    payload = _failure(ensure_env, capsys, ensure_daemon=False)

    assert payload["data"] == WIRE_DATA


def test_the_shell_spelling_is_the_daemons_constant():
    from mobe.core.app.application.onboarding.bootstrap.dispatcher import ACCOUNT_REQUIRED
    from mobe.cli.commands.common.ensure.scope import ACCOUNT_REQUIRED as SHELL_SPELLING

    assert SHELL_SPELLING == ACCOUNT_REQUIRED
