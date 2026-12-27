"""Legacy managed Claude must not use the daemon's native login."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.identity import AgentRegistry, compose_worker_child_launch
from mobe.kernel import HarnessLaunchSpec
from mobe.core.runtime.harness.worker_channel import build_worker_channel


@pytest.fixture
def launch(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    registry = AgentRegistry(tmp_path / "registry.sqlite3", owner="test", machine="host", mobe_home=home)
    agent = registry.create("worker", preferred_harness="claude")
    channel = build_worker_channel(actor=agent.uri, session_ref="session", mobe_home=home,
                                  state_dir=tmp_path / "state", owner="test", node_id="host")
    spec = HarnessLaunchSpec(harness="claude", name="worker", headless=True)
    def compose(root, *, harness=None):
        return compose_worker_child_launch(registry=registry, mobe_home=home, channel=channel,
            environ={"HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(root),
                     "CODEX_HOME": str(root), "PI_CODING_AGENT_DIR": str(root)},
            agent_name="worker", harness=harness)
    try:
        yield registry, channel, spec, compose
    finally:
        registry.close()


def native(root):
    root.mkdir(mode=0o700, parents=True)
    path = root / ".credentials.json"
    path.write_text('{"synthetic":true}')
    path.chmod(0o600)


@pytest.mark.parametrize("harness, selector", [("codex", "CODEX_HOME"), ("pi", "PI_CODING_AGENT_DIR")])
def test_other_harness_roots_remain_unchanged(launch, tmp_path, harness, selector):
    registry, _, _, compose = launch
    bait = tmp_path / "host-native"
    complete = compose(bait, harness=harness)
    assert complete.environment.for_exec()[selector] == str(bait)
    assert not (Path(registry.home_receipt("worker").path) / "secrets/native/claude").exists()


@pytest.mark.parametrize("bound", [False, True])
def test_claude_without_a_home_of_its_agent_is_refused(tmp_path, bound):
    """Without that folder Claude would use the sign-in, settings and sessions of the computer's user (2026-12-25)."""
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    registry = AgentRegistry(tmp_path / "old.sqlite3", owner="test", machine="host")
    try:
        agent = registry.create("worker", preferred_harness="claude")
        channel = build_worker_channel(actor=agent.uri, session_ref="session", mobe_home=home,
                                      state_dir=tmp_path / "state", owner="test", node_id="host")

        def compose(harness, model=None):
            return compose_worker_child_launch(registry=registry, mobe_home=home, channel=channel,
                environ={"HOME": str(tmp_path)}, agent_name="worker", harness=harness, model_execution=model)

        model = SimpleNamespace(gateway_url="http://127.0.0.1:1") if bound else None
        for harness in ("claude", None):
            with pytest.raises(ValueError, match="claude needs the private home of this agent"):
                compose(harness, model)
        assert "MOBE_AGENT_DIR" not in compose("codex", model).environment.for_exec()
    finally:
        registry.close()
