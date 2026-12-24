"""The loopback check keeps the job's proxy and bypasses it only for loopback.

Regression for runs 2026-10-30..11-06: the runner blanked every proxy name, so
the real Claude worker's cold ``uv run --with claude-agent-sdk`` resolve had no
route out of the CI container and hung in ``sdk-ready`` until the 60 s start
budget killed it (run 50549). These tests start no program.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest


RUNNER = Path(__file__).resolve().parents[4] / "contract/e2e/_terminal_agents.py"


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Any:
    spec = importlib.util.spec_from_file_location("loopback_proxy_route", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec.loader.exec_module(module)
    return module


def test_proxy_names_are_not_overridden(runner: Any) -> None:
    route = runner.loopback_no_proxy({"HTTPS_PROXY": "http://proxy:7896"})
    assert set(route) == {"NO_PROXY", "no_proxy"}


def test_loopback_hosts_lead_and_inherited_entries_survive(runner: Any) -> None:
    route = runner.loopback_no_proxy(
        {"NO_PROXY": "localhost, tailscale,.ts.net,127.0.0.1", "no_proxy": "ignored"}
    )
    assert route["NO_PROXY"] == "127.0.0.1,localhost,::1,tailscale,.ts.net"
    assert route["no_proxy"] == route["NO_PROXY"]


def test_lowercase_no_proxy_is_read_when_uppercase_is_absent(runner: Any) -> None:
    route = runner.loopback_no_proxy({"no_proxy": "forgejo"})
    assert route["NO_PROXY"] == "127.0.0.1,localhost,::1,forgejo"


def test_no_inherited_entries_still_bypasses_loopback(runner: Any) -> None:
    assert runner.loopback_no_proxy({})["NO_PROXY"] == "127.0.0.1,localhost,::1"


def test_the_scripted_model_applies_the_route_and_drops_foreign_settings(
    runner: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(runner, "magpie_binary", lambda: "/opt/magpie")
    daemon = SimpleNamespace(root=tmp_path, env={
        "PATH": "/usr/bin", "HTTPS_PROXY": "http://proxy:7896", "NO_PROXY": "forgejo",
        "ANTHROPIC_API_KEY": "real", "CLAUDE_CONFIG_DIR": "/real", "XDG_RUNTIME_DIR": "/run/user/1",
    })
    runner.ScriptedModel(daemon, SimpleNamespace())
    assert daemon.env["HTTPS_PROXY"] == "http://proxy:7896"
    assert daemon.env["NO_PROXY"] == "127.0.0.1,localhost,::1,forgejo"
    assert daemon.env["HOME"] == str(tmp_path / "user")
    assert daemon.env["XDG_RUNTIME_DIR"] == "/run/user/1"
    assert not {"ANTHROPIC_API_KEY", "CLAUDE_CONFIG_DIR"} & set(daemon.env)
