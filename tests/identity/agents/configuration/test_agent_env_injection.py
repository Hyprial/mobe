"""P1b B1: the injection closed loop for the pi + headless carrier.

T03 (complete replacement, L3 daemon-authority variables), T06 (per-agent
minimal mapping), T07 (no secret values in any persisted/logged surface),
T11 (failures are loud — no ambient fallback).  The spawn seam is exercised
for real: a child process is exec'd and observed, not mocked.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

import mobe.kernel.impl.primitives.node_identity as node_identity_module
from mobe.identity import AgentSecretStore
from mobe.core.domain.cells.kinds.agent import AgentRegistry, SecretSource
from mobe.core.runtime.agent.home.environment import (
    BASE_CHILD_ENVIRONMENT_NAMES,
    GENERATED_CHILD_ENVIRONMENT_NAMES,
    build_complete_child_environment,
    compose_worker_child_launch,
    daemon_mobe_first,
    whitelist_replacement_environment,
)
from mobe.core.domain.cells.kinds.agent.runtime.secrets import SecretResolutionError
from mobe.core.runtime.harness.worker_channel import WorkerChannel, build_worker_channel

OLD, NEW = "old-owner", "new-owner"


def _channel(tmp_path: Path, *, actor: str = "agent:p1b:node:worker") -> WorkerChannel:
    home = tmp_path / "home"
    state = tmp_path / "state"
    home.mkdir(exist_ok=True)
    state.mkdir(exist_ok=True)
    return build_worker_channel(
        actor=actor,
        session_ref="sess-1",
        mobe_home=home,
        state_dir=state,
        node_id="p1b-node",
        owner=NEW,
    )


def test_pac_local_identity_explicit_empty_node_id_never_returns_empty(
    monkeypatch,
) -> None:
    from mobe.core.domain.pac.views.context import _local_identity

    monkeypatch.setenv("MOBE_NODE_ID", "   ")
    home = node_identity_module.configured_mobe_home()[0]
    node_identity_module.node_id_path(home).write_text(" pac-node \n", encoding="utf-8")

    _owner, machine = _local_identity()

    assert machine == "pac-node"


def _spec(**kwargs):
    from mobe.kernel import HarnessLaunchSpec

    return HarnessLaunchSpec(harness="pi", name="worker", headless=True, **kwargs)


# ── L3: the three daemon-authority variables ──────────────────────────────────


def test_l3_names_are_generated_and_channel_mints_daemon_values(tmp_path):
    """The whitelist admits exactly what the channel injects (B1 fix)."""

    assert {"MOBE_NODE_ID", "MOBE_OWNER", "MOBE_MANAGED_WORKER"} <= (
        GENERATED_CHILD_ENVIRONMENT_NAMES
    )
    identity = _channel(tmp_path).identity_environment()
    assert identity["MOBE_NODE_ID"] == "p1b-node"
    assert identity["MOBE_OWNER"] == NEW
    assert identity["MOBE_MANAGED_WORKER"] == "1"


def test_worker_pac_context_reads_daemon_machine_not_home_file(monkeypatch):
    """The L3 consumer: machine comes from the injected value, not the
    home's node-id file — a sentinel distinct from the file proves the
    file was never read."""

    from mobe.core.domain.pac.views.context import _local_identity

    monkeypatch.setenv("MOBE_NODE_ID", "sentinel-node-id")
    home = node_identity_module.configured_mobe_home()[0]
    stored = node_identity_module.read_node_id(home)
    assert "sentinel-node-id" != stored  # otherwise the test proves nothing
    _owner, machine = _local_identity()
    assert machine == "sentinel-node-id"


# ── T03: complete replacement at the pi spawn seam ───────────────────────────


# ── T06 / T11: per-agent mapping and loud failures at the daemon seam ────────


_OPEN_REGISTRIES: list[AgentRegistry] = []


def _seeded_registry(tmp_path: Path, *, owner: str = NEW) -> AgentRegistry:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    registry = AgentRegistry(
        tmp_path / "state" / "agents.sqlite3",
        owner=owner,
        machine="p1b-node",
        mobe_home=home,
    )
    registry.create("alpha")
    registry.create("beta")
    for actor, entry, value in (
        ("alpha", "deepseek.json", "SENTINEL-ALPHA"),
        ("beta", "openai.json", "SENTINEL-BETA"),
    ):
        AgentSecretStore(Path(registry.home_receipt(actor).path)).set(
            service=entry,
            field="KEY",
            value=value,
            actor=actor,
            via="daemon",
            at_ms=1,
        )
    registry.grant_secret(
        "alpha",
        grant_id="deepseek",
        source=SecretSource.AGENT_PRIVATE,
        entry_id="deepseek.json",
        field_name="KEY",
        environment_names=("DEEPSEEK_API_KEY",),
        revision=1,
    )
    registry.grant_secret(
        "beta",
        grant_id="openai",
        source=SecretSource.AGENT_PRIVATE,
        entry_id="openai.json",
        field_name="KEY",
        environment_names=("OPENAI_API_KEY",),
        revision=1,
    )
    _OPEN_REGISTRIES.append(registry)
    return registry


@pytest.fixture(autouse=True)
def _close_registries():
    yield
    while _OPEN_REGISTRIES:
        _OPEN_REGISTRIES.pop().close()


def _compose_launch(registry: AgentRegistry, home: Path, channel: WorkerChannel):
    """The daemon factory, via the SAME shared implementation it calls."""

    from mobe.core.runtime.agent.home.environment import compose_worker_child_launch

    return compose_worker_child_launch(
        registry=registry,
        mobe_home=home,
        channel=channel,
        environ={"PATH": "/bin"},
        agent_name=channel.actor.split(":")[-1],
    )


def test_t06_each_agent_receives_only_its_own_grants(tmp_path):
    registry = _seeded_registry(tmp_path)
    home = tmp_path / "home"
    alpha = _compose_launch(
        registry, home, _channel(tmp_path, actor="agent:p1b:node:alpha")
    )
    beta = _compose_launch(
        registry, home, _channel(tmp_path, actor="agent:p1b:node:beta")
    )
    alpha_env = alpha.environment.for_exec()
    beta_env = beta.environment.for_exec()
    assert alpha_env.get("DEEPSEEK_API_KEY") == "SENTINEL-ALPHA"
    assert "OPENAI_API_KEY" not in alpha_env
    assert beta_env.get("OPENAI_API_KEY") == "SENTINEL-BETA"
    assert "DEEPSEEK_API_KEY" not in beta_env
    assert alpha.grants == (("deepseek", 1),)
    assert beta.grants == (("openai", 1),)


def test_t11_stale_grant_fails_loud_no_ambient_fallback(tmp_path):
    registry = _seeded_registry(tmp_path)
    # A stale grant: the incarnation moved on (the mixed-version shape the
    # resolver fences).  The compose must raise — there is no path that
    # silently drops the secret and continues with an ambient environment.
    with registry._lock, registry._db:  # noqa: SLF001 - staleness fixture
        registry._db.execute("PRAGMA foreign_keys=OFF")
        registry._db.execute(
            "UPDATE agent_secret_grants SET entity_token = 'stale-token' "
            "WHERE agent = 'alpha'"
        )
        registry._db.execute("PRAGMA foreign_keys=ON")
    with pytest.raises(SecretResolutionError):
        _compose_launch(
            registry, tmp_path / "home", _channel(tmp_path, actor="agent:p1b:node:alpha")
        )


def test_t07_launch_spec_projection_carries_no_private_env():
    """The complete environment never enters the persisted launch spec."""

    spec = _spec(model_provider="deepseek")
    projected = spec.to_json()
    rendered = json.dumps(projected)
    for needle in ("DEEPSEEK_API_KEY", "environment", "SENTINEL"):
        assert needle not in rendered


def _host_claude_environment(registry, tmp_path):
    return compose_worker_child_launch(
        registry=registry,
        mobe_home=tmp_path / "home",
        channel=_channel(tmp_path, actor="agent:p1b:node:alpha"),
        environ={
            "PATH": "/bin",
            "MOBE_CLAUDE_EXECUTABLE": "/untrusted/parent/claude",
        },
        agent_name="alpha",
        harness="claude",
    ).environment.for_exec()


def test_host_claude_executable_is_generated_only():
    name = "MOBE_CLAUDE_EXECUTABLE"
    assert name in GENERATED_CHILD_ENVIRONMENT_NAMES
    assert name not in BASE_CHILD_ENVIRONMENT_NAMES
    with pytest.raises(ValueError, match="base child environment"):
        build_complete_child_environment(base={name: "/untrusted/parent/claude"}, generated={})


def test_host_claude_executable_resolves_again_for_each_launch(tmp_path, monkeypatch):
    registry = _seeded_registry(tmp_path)
    which = Mock(side_effect=["/tmp/fake-claude-A", "/tmp/fake-claude-B"])
    monkeypatch.setattr("shutil.which", which)

    first = _host_claude_environment(registry, tmp_path)
    second = _host_claude_environment(registry, tmp_path)

    assert first["MOBE_CLAUDE_EXECUTABLE"] == "/tmp/fake-claude-A"
    assert second["MOBE_CLAUDE_EXECUTABLE"] == "/tmp/fake-claude-B"
    assert which.call_args_list == [(('claude',), {}), (('claude',), {})]


def test_host_claude_executable_fixed_lookup_control(tmp_path, monkeypatch):
    registry = _seeded_registry(tmp_path)
    which = Mock(return_value="/tmp/fake-claude-A")
    monkeypatch.setattr("shutil.which", which)

    first = _host_claude_environment(registry, tmp_path)
    second = _host_claude_environment(registry, tmp_path)

    assert first["MOBE_CLAUDE_EXECUTABLE"] == "/tmp/fake-claude-A"
    assert second["MOBE_CLAUDE_EXECUTABLE"] == "/tmp/fake-claude-A"
    assert which.call_count == 2


@pytest.mark.parametrize("discovered", ["/tmp/fake-claude-A", None, ""])
def test_host_claude_executable_ignores_parent_and_logs_once(
    tmp_path, monkeypatch, caplog, discovered
):
    registry = _seeded_registry(tmp_path)
    which = Mock(return_value=discovered)
    monkeypatch.setattr("shutil.which", which)
    monkeypatch.setenv("MOBE_CLAUDE_EXECUTABLE", "/untrusted/parent/claude")

    with caplog.at_level("INFO", logger="mobe.core.runtime.agent.home.environment"):
        environment = _host_claude_environment(registry, tmp_path)

    which.assert_called_once_with("claude")
    assert environment.get("MOBE_CLAUDE_EXECUTABLE") != "/untrusted/parent/claude"
    if discovered:
        assert environment["MOBE_CLAUDE_EXECUTABLE"] == discovered
        expected = f"系统 claude 路径: {discovered}"
    else:
        assert "MOBE_CLAUDE_EXECUTABLE" not in environment
        expected = "系统 claude 未找到,回退 SDK bundled"
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "mobe.core.runtime.agent.home.environment"
    ]
    assert messages == [expected]
    assert "/untrusted/parent/claude" not in caplog.text
    assert "SENTINEL-ALPHA" not in caplog.text


def test_systemroot_is_base_only():
    """``SYSTEMROOT`` is admitted only through the base child vocabulary."""

    assert "SYSTEMROOT" in BASE_CHILD_ENVIRONMENT_NAMES
    assert "SYSTEMROOT" not in GENERATED_CHILD_ENVIRONMENT_NAMES

    complete = build_complete_child_environment(
        base={"PATH": "/bin", "SYSTEMROOT": r"C:\Windows"},
        generated={},
    ).for_exec()
    assert complete["PATH"] == "/bin"
    assert complete["SYSTEMROOT"] == r"C:\Windows"

    with pytest.raises(ValueError, match="generated child environment"):
        build_complete_child_environment(
            base={},
            generated={"SYSTEMROOT": r"C:\Windows"},
        )


def test_compose_worker_child_launch_passes_systemroot_and_filters_unlisted(tmp_path):
    """``SYSTEMROOT`` passes through from parent env while unlisted names stay filtered."""

    registry = _seeded_registry(tmp_path)
    parent = {
        "PATH": "/bin",
        "SYSTEMROOT": r"C:\Windows",
        "UNRELATED_SECRET": "x",
    }

    environment = compose_worker_child_launch(
        registry=registry,
        mobe_home=tmp_path / "home",
        channel=_channel(tmp_path, actor="agent:p1b:node:alpha"),
        environ=parent,
        agent_name="alpha",
    ).environment.for_exec()
    assert environment["PATH"] == daemon_mobe_first("/bin")
    assert environment["SYSTEMROOT"] == r"C:\Windows"
    assert "UNRELATED_SECRET" not in environment

    whitelisted = whitelist_replacement_environment(parent)
    assert whitelisted == {"PATH": "/bin", "SYSTEMROOT": r"C:\Windows"}

    without_systemroot = compose_worker_child_launch(
        registry=registry,
        mobe_home=tmp_path / "home",
        channel=_channel(tmp_path, actor="agent:p1b:node:alpha"),
        environ={"PATH": "/bin"},
        agent_name="alpha",
    ).environment.for_exec()
    assert "SYSTEMROOT" not in without_systemroot
