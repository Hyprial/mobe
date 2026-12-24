# Decision record (file header; no inline comments by repository rule):
# - Pins today's check_agent refusal text when TERMINAL_AGENT_TELEPORT_ENABLED
#   is off (its default), and verifies no environment variable turns it on.
# - Verifies that enabling TERMINAL_AGENT_TELEPORT_ENABLED admits terminal
#   claude/codex/pi agents while keeping every headless preflight check (home,
#   adapter bindings, home/workspace cwd, wrong target) and keeping agy refused.
"""Preflight pinning and terminal-agent admission behind the internal switch."""

from __future__ import annotations

from pathlib import Path

import pytest

import mobe.core.engine.teleport as teleport_pkg

from .fakes import (
    AGENT,
    SOURCE_NODE,
    TARGET_NODE,
    expect_failure,
    make_agent,
    rig,
)


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "agents" / AGENT
    (home / "workspace").mkdir(parents=True, exist_ok=True)
    return home


def test_internal_switch_is_off_by_default_and_ignores_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert teleport_pkg.TERMINAL_AGENT_TELEPORT_ENABLED is False
    assert teleport_pkg.terminal_agent_teleport_enabled() is False
    monkeypatch.setenv("MOBE_TERMINAL_AGENT_TELEPORT", "1")
    monkeypatch.setenv("TERMINAL_AGENT_TELEPORT_ENABLED", "1")
    assert teleport_pkg.terminal_agent_teleport_enabled() is False

    r = rig(tmp_path, agent=make_agent(_home(tmp_path), headless=False))
    error = expect_failure(r.run)
    assert error.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert error.message == f"agent {AGENT!r} is not a headless worker"
    assert r.link_ops() == []


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_default_off_keeps_exact_non_headless_refusal_text(
    tmp_path: Path, harness: str, dry_run: bool
) -> None:
    r = rig(
        tmp_path,
        agent=make_agent(_home(tmp_path), harness=harness, headless=False),
    )
    error = expect_failure(lambda: r.run(dry_run=dry_run))
    assert error.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert error.message == f"agent {AGENT!r} is not a headless worker"
    assert r.link_ops() == []


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_switch_on_accepts_supported_terminal_agents_and_requests_dormant_landing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    r = rig(
        tmp_path,
        agent=make_agent(_home(tmp_path), harness=harness, headless=False),
    )
    result = r.run()
    assert result["ok"] is True
    by_name = {event[0]: event for event in r.events}
    assert by_name["prepare"][2].landing_mode == "dormant"
    assert by_name["receive"][2].landing_mode == "dormant"


def test_switch_on_keeps_headless_agents_on_stopped_landing_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    r = rig(tmp_path, agent=make_agent(_home(tmp_path), headless=True))
    result = r.run()
    assert result["ok"] is True
    by_name = {event[0]: event for event in r.events}
    assert by_name["prepare"][2].landing_mode == "stopped"
    assert by_name["receive"][2].landing_mode == "stopped"


@pytest.mark.parametrize("headless", [False, True])
@pytest.mark.parametrize("switch", [False, True])
def test_agy_stays_refused_regardless_of_mode_or_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, headless: bool, switch: bool
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", switch)
    r = rig(
        tmp_path,
        agent=make_agent(_home(tmp_path), harness="agy", headless=headless),
    )
    error = expect_failure(r.run)
    assert error.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert r.link_ops() == []


@pytest.mark.parametrize(
    ("overrides", "expected_code"),
    [
        ({"no_home": True}, "TELEPORT_RUNTIME_UNSUPPORTED"),
        ({"adapter_bindings": None}, "TELEPORT_RUNTIME_UNSUPPORTED"),
        ({"adapter_bindings": ("lark-main",)}, "TELEPORT_RUNTIME_UNSUPPORTED"),
        ({"bad_cwd": True}, "TELEPORT_RUNTIME_UNSUPPORTED"),
        ({"same_node": True}, "TELEPORT_WRONG_TARGET"),
    ],
    ids=["no-home", "unknown-adapters", "bound-adapter", "outside-workspace", "same-node"],
)
def test_terminal_agents_keep_every_headless_preflight_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict,
    expected_code: str,
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    home = None if overrides.get("no_home") else _home(tmp_path)
    kwargs: dict = {"headless": False}
    if "adapter_bindings" in overrides:
        kwargs["adapter_bindings"] = overrides["adapter_bindings"]
    if overrides.get("bad_cwd") and home is not None:
        kwargs["cwd"] = home.parent / "elsewhere"
    r = rig(tmp_path, agent=make_agent(home, **kwargs))
    target = SOURCE_NODE if overrides.get("same_node") else TARGET_NODE
    error = expect_failure(lambda: r.run(to=target))
    assert error.code == expected_code
    assert r.link_ops() == []


@pytest.mark.parametrize(
    ("headless", "landing"), [(True, "stopped"), (False, "dormant")]
)
def test_failed_cleanup_names_how_the_agent_landed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, headless: bool, landing: str
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    r = rig(tmp_path, agent=make_agent(_home(tmp_path), headless=headless))
    r.host.failures["remove"] = RuntimeError("home was not deleted")
    error = expect_failure(r.run)
    assert error.code == "TELEPORT_SOURCE_CLEANUP_FAILED"
    assert error.message.startswith(
        f"agent {AGENT!r} landed {landing} on {TARGET_NODE!r} as "
    )
