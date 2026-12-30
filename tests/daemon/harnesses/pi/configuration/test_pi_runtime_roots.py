"""The private folders of a Pi agent: transfer, sign-in and recovery use exactly these."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.core.domain.cells.kinds.agent.runtime import resolve_agent_runtime_context
from mobe.core.edge.adapters.provider.provider_auth import HelperOutcome, ProviderAuthCoordinator
from mobe.core.engine.transfer.archive.session_files import locate_session_file, session_target_path
from mobe.core.runtime.agent.home.environment import compose_worker_child_launch
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.identity import RuntimeCapabilityStore
from tests.daemon.harnesses.pi.extension._pi_test_support import node_environment, sdk_root
from tests.support.identity.tool_profile import TEST_TOOL_PROFILE

NODE = shutil.which("node")
PI_ROOT = sdk_root(required=False)


def _real_p22_context(tmp_path: Path, *, seeded_settings: bool = True):
    repository = tmp_path / "repo"
    cwd = repository / "nested"
    cwd.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    config = tmp_path / "personality"
    settings = config / "native" / "pi" / "settings.json"
    settings.parent.mkdir(parents=True)
    if seeded_settings:
        settings.write_text(
            '{"defaultProvider":"openai","defaultModel":"gpt-4o-mini"}\n',
            encoding="utf-8",
        )
    context_file = config / "native" / "pi" / "AGENTS.md"
    context_file.write_text("P23_PI_P22_CONTEXT\n", encoding="utf-8")
    mobe_home = tmp_path / "mobe"
    mobe_home.mkdir()
    registry = AgentRegistry(
        tmp_path / "state" / "agents.sqlite3",
        owner="p23-owner",
        machine="p23-node",
        mobe_home=mobe_home,
    )
    registry.create(
        "worker",
        cwd=str(cwd),
        config={
            "sources": [{"path": str(config), "required": True}],
            "discovery": "explicit-only",
        },
    )
    registry.ensure_home("worker")
    context = resolve_agent_runtime_context(
        registry=registry,
        agent_name="worker",
        harness="pi",
        cwd=str(cwd),
        tool_profile=TEST_TOOL_PROFILE,
    )
    assert context is not None
    channel = build_worker_channel(
        actor=registry.require("worker").uri,
        session_ref="p23-channel",
        mobe_home=mobe_home,
        state_dir=tmp_path / "daemon-state",
        runtime_context=context,
    )
    launch = compose_worker_child_launch(
        registry=registry,
        mobe_home=mobe_home,
        channel=channel,
        environ={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/ambient"},
        agent_name="worker",
    )
    return registry, repository, cwd, context, channel, launch


@pytest.mark.skipif(os.name == "nt", reason="legacy 0644 reproduction requires POSIX modes")
@pytest.mark.skipif(NODE is None or PI_ROOT is None, reason="the real node and installed Pi SDK are required")
@pytest.mark.parametrize("chmod_before_rebind", [False, True])
def test_operator_rebind_recovers_real_pi_corruption_without_erasing_evidence(
    tmp_path: Path, chmod_before_rebind: bool,
):
    from mobe.core.domain.cells.kinds.agent import AgentConfigError
    from mobe.core.domain.cells.kinds.agent.config_rebind.service import run_config_rebind

    registry, _repository, cwd, context, _channel, _complete = _real_p22_context(
        tmp_path, seeded_settings=False,
    )
    class QuiescentOwner:
        require = registry.require
        home_receipt = registry.home_receipt

        def quiescence(self, _actor):
            return {"quiescent": True}

        def bind_config_quiescent(self, actor, *, config, expected_current_config_digest):
            bound = registry.bind_agent_config(
                actor, config=config, expected_entity_token=registry.require(actor).entity_token,
                expected_current_config_digest=expected_current_config_digest,
            )
            return bound, self.quiescence(actor)

    try:
        source = Path(registry.require("worker").config.source)
        for path in (source, *source.rglob("*")):
            path.chmod(0o700 if path.is_dir() else 0o600)
        script = """
import { pathToFileURL } from 'node:url';
const { SettingsManager } = await import(pathToFileURL(process.argv[1] + '/dist/index.js'));
process.umask(0o022);
const settings = SettingsManager.create(process.argv[2], process.argv[3], {projectTrusted:true});
settings.setDefaultThinkingLevel('low');
await settings.flush();
if (settings.drainErrors().length) throw Error('legacy write failed');
"""
        subprocess.run(
            [NODE, "--input-type=module", "-e", script, str(PI_ROOT), str(cwd),
             str(context.roots.projection_root)], check=True, capture_output=True, timeout=30,
            env=node_environment(context.roots.tool_home, {"PI_OFFLINE": "1", "PI_TELEMETRY": "0"}),
        )
        def resolve():
            return resolve_agent_runtime_context(
                registry=registry, agent_name="worker", harness="pi", cwd=str(cwd),
                tool_profile=TEST_TOOL_PROFILE,
            )
        path = context.roots.projection_root / "settings.json"
        with pytest.raises(AgentConfigError, match="settings.json mode must be 0600"):
            resolve()
        if chmod_before_rebind:
            path.chmod(0o600)
            with pytest.raises(AgentConfigError, match="drifted after publication: settings.json"):
                resolve()
        corrupt_bytes = path.read_bytes()
        corrupt_mode = path.stat().st_mode
        original = registry.require("worker")
        preview = run_config_rebind(
            QuiescentOwner(), "worker", source=str(source), rollback_receipt_id=None, dry_run=True,
        )
        assert preview["projectionChanges"] == [{
            "harness": "pi", "path": "settings.json",
            "changes": ["unexpected"] if chmod_before_rebind else ["unexpected", "mode"],
            "action": "omit-from-new-projection",
        }]
        assert registry.require("worker") == original
        result = run_config_rebind(
            QuiescentOwner(), "worker", source=str(source), rollback_receipt_id=None, dry_run=False,
        )
        assert result["projectionChanges"] == preview["projectionChanges"]
        recovered = resolve()
        assert recovered.roots.projection_root != context.roots.projection_root
        assert not (recovered.roots.projection_root / "settings.json").exists()
        assert path.read_bytes() == corrupt_bytes
        assert path.stat().st_mode == corrupt_mode
        assert registry.require("worker").entity_token == original.entity_token
    finally:
        registry.close()


def test_t13_transfer_locator_consumes_p22_session_root(tmp_path: Path) -> None:
    registry, _repository, cwd, context, _channel, _complete = _real_p22_context(
        tmp_path
    )
    session_ref = "p23-transfer"
    session_dir = context.roots.session_root
    session_dir.mkdir(parents=True, exist_ok=True)
    session_file = session_dir / f"2026-09-23T00-00-00-000Z_{session_ref}.jsonl"
    session_file.write_text(
        json.dumps(
            {
                "type": "session",
                "version": 3,
                "id": session_ref,
                "timestamp": "2026-09-23T00:00:00.000Z",
                "cwd": str(cwd),
            }
        )
        + "\n",
        encoding="utf-8",
    )
    try:
        assert locate_session_file(
            "pi",
            str(cwd),
            session_ref,
            home=tmp_path / "ambient-home",
            runtime_context=context,
        ) == session_file
        target = session_target_path(
            "pi",
            str(cwd),
            Path("/source") / session_file.name,
            session_ref,
            home=tmp_path / "ambient-home",
            runtime_context=context,
        )
        assert target == session_file
    finally:
        registry.close()


class _RouteRunner:
    def __init__(self, environment: dict[str, str]) -> None:
        self.environment = environment
        self.calls: list[str] = []

    def __call__(self, provider: str, _on_device_code, *, stop=None):
        self.calls.append(provider)
        return HelperOutcome.FAILED


def test_t14_provider_auth_routes_two_agents_to_their_own_native_roots(
    tmp_path: Path,
) -> None:
    registry_a, *_rest_a, context_a, _channel_a, _launch_a = _real_p22_context(
        tmp_path / "a"
    )
    registry_b, *_rest_b, context_b, _channel_b, _launch_b = _real_p22_context(
        tmp_path / "b"
    )
    store = RuntimeCapabilityStore(tmp_path / "runtime-capabilities.json")
    legacy = _RouteRunner({})
    routes: dict[str, _RouteRunner] = {}
    log_events: list[str] = []

    def factory(context):
        environment = context.environment()
        runner = _RouteRunner(environment)
        routes[context.entity_token] = runner
        return runner

    valid_tokens = {context_a.entity_token, context_b.entity_token}
    coordinator = ProviderAuthCoordinator(
        capability_store=store,
        owner_key="owner-key",
        notifier=lambda _text, *, idempotency_key: idempotency_key,
        helper_runner=legacy,
        auth_path=tmp_path / "legacy-auth.json",
        host="test-host",
        stop=threading.Event(),
        runtime_helper_factory=factory,
        runtime_context_validator=lambda context: context.entity_token
        in valid_tokens,
        logger=lambda event, **_fields: log_events.append(event),
    )
    failure = (
        "OAuth refresh failed for openai-codex: OpenAI Codex token refresh "
        "unauthorized (status 400): The provided authorization grant is invalid"
    )
    try:
        for worker, context in (("worker-a", context_a), ("worker-b", context_b)):
            coordinator.handle_turn_failure(
                failure,
                harness="pi",
                provider="openai-codex",
                model="gpt-5.1-codex",
                worker=worker,
                runtime_context=context,
            )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(
            not routes.get(context.entity_token)
            or not routes[context.entity_token].calls
            for context in (context_a, context_b)
        ):
            time.sleep(0.01)
        assert legacy.calls == []
        assert routes[context_a.entity_token].calls == ["openai-codex"]
        assert routes[context_b.entity_token].calls == ["openai-codex"]
        assert routes[context_a.entity_token].environment[
            "PI_CODING_AGENT_DIR"
        ] == str(context_a.roots.native_root)
        assert routes[context_b.entity_token].environment[
            "PI_CODING_AGENT_DIR"
        ] == str(context_b.roots.native_root)
        assert store.list("owner-key") == ()

        stale = replace(context_a, entity_token="stale-incarnation")
        coordinator.handle_turn_failure(
            failure,
            harness="pi",
            provider="openai-codex",
            model="gpt-5.1-codex",
            worker="stale",
            runtime_context=stale,
        )
        assert "stale-incarnation" not in routes
        assert "provider.auth.runtime-context.rejected" in log_events
    finally:
        registry_a.close()
        registry_b.close()
