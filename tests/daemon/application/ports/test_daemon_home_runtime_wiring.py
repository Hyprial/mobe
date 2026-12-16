"""The actual daemon composition publishes native homes through real preparers."""

from tests.support.identity.incarnations import seed_legacy_guest

import time

import pytest

from mobe.core.app.composition.domains import AgentSessionDomains
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from tests.support.identity.tool_profile import TEST_TOOL_PROFILE


@pytest.mark.parametrize("harness,filename,content", [
    ("claude", "settings.json", "{}\n"),
    ("codex", "config.toml", 'cli_auth_credentials_store = "file"\n'),
    ("pi", "settings.json", "{}\n"),
])
def test_daemon_domains_publish_real_native_home(tmp_path, harness, filename, content):
    source = tmp_path / "personality"
    config_file = source / "native" / harness / filename
    config_file.parent.mkdir(parents=True)
    config_file.write_text(content)
    home = tmp_path / "home"
    home.mkdir()
    desired = DesiredStateStore(tmp_path / "state" / "desired-state.json")
    domains = AgentSessionDomains(
        database=tmp_path / "state" / "agents.sqlite3",
        desired_state=desired, owner="owner", node_id="node",
        mobe_home=home,
        worker_running=lambda *_args, **_kwargs: False, clock=time.time,
    )
    try:
        domains.agents.create(
            "worker", cwd=str(tmp_path / "work"),
            config={"sources": [{"path": str(source), "required": True}], "discovery": "explicit-only"},
        )
        context = domains.agent.prepare_runtime_context(
            "worker", harness, str(tmp_path / "work"), TEST_TOOL_PROFILE
        )
        assert context is not None and context.authority_prepared
        assert context.roots.native_root.is_relative_to(home)
        if harness != "pi":
            assert (context.roots.native_root / filename).read_text() == content
            session_name = "projects" if harness == "claude" else "sessions"
            link = context.roots.native_root / session_name
            assert link.is_symlink()
            assert link.resolve() == context.roots.session_root.resolve()
        else:
            # Pi has no native publication provider; its optional port remains
            # absent rather than borrowing a Claude/Codex native view.
            assert not (context.roots.native_root / filename).exists()
    finally:
        assert domains.close()


def test_headless_pi_uses_agent_home_and_distinct_member_channels(tmp_path, monkeypatch):
    import shutil

    from mobe.core.runtime.harness.runtime import launcher
    from mobe.kernel import canonical_agent_uri, member_actor_uri
    from tests.daemon.application.composition.composition.test_final_composition_lifecycle import (
        _close_application,
        _isolated_application,
    )
    from tests.daemon.harnesses.actors.authority.support import _Process
    from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    app = _isolated_application(
        state_dir=tmp_path / "state", socket_path=tmp_path / "daemon.sock",
        node_id="node-1", owner="owner", network_isolated=True, mobe_home=home,
    )
    workers = {}

    class Process(_Process):
        def __init__(self, spec, *, worker_channel, **kwargs):
            super().__init__()
            workers[spec.member] = worker_channel

    monkeypatch.setattr(launcher, "PiRpcProcess", Process)
    monkeypatch.setattr(shutil, "which", lambda name: str(tmp_path / name))
    try:
        app._start_runtime()
        source = tmp_path / "source"
        source.mkdir()
        agent = app.agents.create(
            "worker", config={"sources": [{"path": str(source), "required": True}], "discovery": "explicit-only"},
        )
        cwd = tmp_path / "work"
        cwd.mkdir()
        start = {"name": agent.actor, "harness": "pi", "mode": "headless", "cwd": str(cwd)}
        refused = _wire_af_unix(app, "agent.start", {**start, "member": "harness", "approve": False})
        assert refused["error"]["code"] == "HARNESS_LAUNCH_UNTRUSTED"
        invalid = _wire_af_unix(app, "agent.start", {**start, "member": ["harness"], "approve": True})
        assert invalid["error"]["code"] == "INVALID_ARGUMENT"
        assert not workers
        for member in ("harness", "harness-2"):
            response = _wire_af_unix(app, "agent.start", {**start, "member": member, "approve": True})
            assert response.get("result", {}).get("running") is True, response
            channel = workers[member]
            assert channel.actor == canonical_agent_uri(app.owner, app.node_id, member_actor_uri(agent.actor, member))
            assert channel.runtime_context.entity_token == agent.entity_token
            assert channel.runtime_context.roots.native_root.is_relative_to(home)
        assert workers["harness"].session_ref != workers["harness-2"].session_ref
    finally:
        _close_application(app)


@pytest.mark.parametrize("harness,headless,member,pinned", [
    ("pi", True, "worker", None),
    ("pi", True, "second", "guest"),
    ("claude", False, "second", None),
    ("codex", False, "second", "guest"),
    ("pi", False, "second", None),
    ("codex", True, "second", None),
])
def test_worker_channel_preserves_home_and_route(tmp_path, monkeypatch, harness, headless, member, pinned):
    from mobe.core.runtime import harness as runtime
    from mobe.kernel import HarnessLaunchSpec, canonical_agent_uri, member_actor_uri
    from tests.daemon.application.composition.composition.test_final_composition_lifecycle import (
        _close_application,
        _isolated_application,
    )

    factories = []
    original = runtime.HarnessLauncher

    def capture(*args, **kwargs):
        factories.append(kwargs["worker_channel_factory"])
        return original(*args, **kwargs)

    monkeypatch.setattr(runtime, "HarnessLauncher", capture)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    app = _isolated_application(
        state_dir=tmp_path / "state", socket_path=tmp_path / "daemon.sock",
        node_id="node-1", owner="owner", network_isolated=True, mobe_home=home,
    )
    try:
        app._start_runtime()
        agent = (
            seed_legacy_guest(app.agents, "worker", owner=pinned)
            if pinned else app.agents.create("worker")
        )
        domains = app._agent_session_domains.agent
        calls = []
        original_prepare = domains.prepare_runtime_context

        def observe(address, *args, **kwargs):
            calls.append(address)
            return original_prepare(address, *args, **kwargs)

        monkeypatch.setattr(domains, "prepare_runtime_context", observe)
        spec = HarnessLaunchSpec(harness, "worker", headless, member=member, pinned_owner=pinned)
        channel = factories[0](spec)
        assert calls == [agent.uri]
        expected = agent.uri if member == "worker" else canonical_agent_uri(
            pinned or app.owner, app.node_id, member_actor_uri(agent.actor, member)
        )
        assert channel.actor == expected
    finally:
        _close_application(app)
