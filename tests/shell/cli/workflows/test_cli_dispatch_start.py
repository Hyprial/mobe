"""Thin tier startup uses real daemon selection/audit and existing lifecycle fixture."""
from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mobe.kernel.impl.ipc.client import _DAEMON_IPC_ROUNDTRIP_SECONDS
from mobe.kernel import ipc_errors
from mobe.core.app.application import DaemonRequestError
from mobe.kernel import TIERS

from tests.identity.agents.registry.entity.support import application
from tests.identity.agents.registry.entity.support import _close_test_applications as _close_test_applications
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
import shutil as _cli_shutil
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


@pytest.fixture
def wired(tmp_path, monkeypatch):
    app = application(tmp_path / "state")
    calls = []

    def ipc(method, params=None, *, timeout=None):
        # Mirror the request port once: an omitted timeout means the single
        # ordinary round-trip default, never a per-candidate probe budget.
        calls.append(
            (
                method,
                params,
                _DAEMON_IPC_ROUNDTRIP_SECONDS if timeout is None else timeout,
            )
        )
        try:
            return app.handle(method, params or {})
        except DaemonRequestError as error:
            raise _cli_get_services().CliError(error.code, str(error), error.data) from error

    monkeypatch.setattr(_cli_support, "_daemon_request", ipc)
    monkeypatch.setattr(_cli_shutil, "which", lambda _: "/usr/bin/true")
    return app, calls, tmp_path / "state" / "logs" / "daemon.jsonl"


@pytest.mark.parametrize("options", [
    ["--tier", "fast"], ["--provider", "typesafe"], ["--", "--model", "group/other"],
])
def test_retired_start_selectors_are_refused_before_ipc(wired, options):
    app, calls, _ = wired
    result = CliRunner().invoke(_cli_root_app, ["agent", "start", "pi", "--name", "foo", "--headless", "--json", *options])
    assert result.exit_code == 1
    assert json.loads(result.output)["code"] == ipc_errors.INVALID_ARGUMENT
    assert calls == [] and app.agents.get("foo") is None


def test_start_without_cwd_uses_the_bound_agents_workspace(wired):
    from tests.support.model_binding import create_bound

    app, calls, _ = wired
    create_bound(app, "foo", harness="codex")
    result = CliRunner().invoke(_cli_root_app, ["agent", "start", "codex", "--name", "foo", "--headless", "--json"])
    assert result.exit_code == 0, result.output
    _, start, _ = calls[-1]
    assert start["harness"] == "codex" and "modelConfiguration" not in start
    assert app.agents.require("foo").cwd == str(app._agent_session_domains.agent.resolve_workspace_path("foo"))


def test_tier_view_is_still_read_only(wired, monkeypatch):
    from mobe.core.domain.messaging.dispatch import matrix

    seen = []
    real = matrix.resolve

    def spy(tier):
        seen.append(tier)
        return real(tier)

    monkeypatch.setattr(matrix, "resolve", spy)
    listed = CliRunner().invoke(_cli_root_app, ["agent", "tiers", "--json"])
    assert listed.exit_code == 0, listed.output
    assert seen == list(TIERS)
