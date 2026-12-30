"""The actual daemon composition publishes native homes through real preparers."""

import time

import pytest

from mobe.core.app.composition.domains import AgentSessionDomains
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from tests.support.identity.tool_profile import TEST_TOOL_PROFILE
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path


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


def test_pi_uses_agent_home_and_distinct_member_channels(tmp_path, monkeypatch):
    import shutil

    from mobe.core.app.terminals.connector import MemberTerminalConnector
    from mobe.core.app.composition.cells import cell_runtime
    from mobe.kernel import HarnessLaunchSpec, canonical_agent_uri, member_actor_uri
    from tests.daemon.application.composition.composition.test_final_composition_lifecycle import (
        _close_application,
        _isolated_application,
    )
    from tests.daemon.harnesses.actors.authority.support import _Process
    from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix
    from tests.support.members.model_binding import Provider, bind_launch
    from tests.support.runtime.environment import UNIT_USER_ID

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

    monkeypatch.setattr(MemberTerminalConnector, "__call__", lambda _connector, spec, channel, *_launch: Process(spec, worker_channel=channel))
    monkeypatch.setattr(shutil, "which", lambda name: str(tmp_path / name))
    try:
        app.user_id = UNIT_USER_ID
        app.model_provider = Provider()
        app._start_runtime()
        assert cell_runtime(app) is not None
        source = tmp_path / "source"
        source.mkdir()
        agent = app.agents.create(
            "worker", config={"sources": [{"path": str(source), "required": True}], "discovery": "explicit-only"},
        )
        for member in ("harness", "harness-2"):
            bind_launch(app, HarnessLaunchSpec("pi", agent.actor, False, member=member))
        cwd = tmp_path / "work"
        cwd.mkdir()
        start = {"name": agent.actor, "harness": "pi", "cwd": str(cwd)}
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


@pytest.fixture
def worker_factory(tmp_path, monkeypatch):
    from mobe.core.runtime import harness as runtime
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
        yield app, factories[0]
    finally:
        _close_application(app)


@pytest.mark.parametrize("harness,headless,member", [
    ("pi", True, "worker"),
    ("pi", True, "second"),
    ("claude", False, "second"),
    ("codex", False, "second"),
    ("pi", False, "second"),
    ("codex", True, "second"),
])
def test_worker_channel_preserves_home_and_route(worker_factory, monkeypatch, harness, headless, member):
    from mobe.kernel import HarnessLaunchSpec, canonical_agent_uri, member_actor_uri

    app, factory = worker_factory
    agent = app.agents.create("worker")
    domains = app._agent_session_domains.agent
    calls = []
    original_prepare = domains.prepare_runtime_context

    def observe(address, *args, **kwargs):
        calls.append(address)
        return original_prepare(address, *args, **kwargs)

    monkeypatch.setattr(domains, "prepare_runtime_context", observe)
    spec = HarnessLaunchSpec(harness, "worker", headless, member=member)
    channel = factory(spec)
    assert calls == [agent.uri]
    expected = agent.uri if member == "worker" else canonical_agent_uri(
        app.owner, app.node_id, member_actor_uri(agent.actor, member)
    )
    assert channel.actor == expected


@pytest.mark.parametrize("headless", [True, False])
def test_only_the_main_agent_s_codex_channel_has_full_access(worker_factory, headless):
    from mobe.kernel import HarnessLaunchSpec

    app, factory = worker_factory
    app.agents.create("worker")
    main = app.agents.create("mobe")

    def full_access(name, harness):
        return factory(HarnessLaunchSpec(harness, name, headless)).full_access

    assert full_access("mobe", "codex") is False
    app.agents.mark_main(main.actor, expected_entity_token=main.entity_token)
    assert full_access("mobe", "codex") is True
    assert full_access("worker", "codex") is False
    assert full_access("mobe", "pi") is False
