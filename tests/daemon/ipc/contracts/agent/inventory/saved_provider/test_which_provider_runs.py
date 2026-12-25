"""PROBE, not for merging: which model provider does a started Claude really get?

A green case records what happens today, not what should happen. Every case prints one ``ROW`` line with what mobe shows
beside what the program was given.

Real here: the daemon application, its start and wake paths, the launcher, the complete child environment and the files
of the launch. Replaced: the terminal host, which records the command and environment instead of running them, and the
worker process of a background Agent. Every sign-in and key is made up, and nothing opens a connection.

The Magpie case starts from a member that already has its binding: the gateway answer is made up and
``agent.model.configure`` is not part of it. How the real Claude chooses between a sign-in file, a token and a macOS
keychain entry cannot be seen from here.

The file runs unchanged on 0.5.6.2, so arguments that only one version knows are left out by signature.
"""

from __future__ import annotations

import inspect
import json
import os
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.cli.output.status import format_run_state, render_agent_list
from mobe.core.app import actor_custody
from mobe.core.app.application import compose_daemon_worker_launch
from mobe.core.app.application.wiring import delivery_hooks
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.domain.cells.observability.model import RunFacts
from mobe.core.domain.cells.observability.policy import RunPolicy
from mobe.core.domain.cells.observability.reducer import derive_run_state
from mobe.core.domain.pac.contracts.restore import PacRestoreFacts
from mobe.core.edge.adapters.harness.agent_sdk import IsolatedAgentSdkClient
from mobe.core.runtime.agent.interface import logical_configuration
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports import ModelExecution
from mobe.identity import AgentSecretStore, compose_worker_child_launch
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.daemon.harnesses.providers.test_daemon_provider_login import _files

GATEWAY = "http://127.0.0.1:9876"
KEY = "made-up-vendor-key"
VENDOR = "deepseek"
SIGN_IN = ".credentials.json"
TOKENS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")
HOUR_MS = 60 * 60 * 1000


class _Worker(_Process):
    def wait_ready(self, timeout=None):
        return True


def _known(target, **options):
    names = inspect.signature(target).parameters
    return target(**{name: value for name, value in options.items() if name in names})


class Rig:
    def __init__(self, app, folder):
        self.app, self.folder, self.supervisor, self.background = app, folder, Supervisor(), []
        self.connector = MemberTerminalConnector(app, inbox=None, drain_member_turns=lambda: None,
                                                 supervisor_for=lambda _: self.supervisor)
        self.launcher = _known(
            HarnessLauncher, interactive_connectors={"claude": self.connector}, agent_sdk_factory=self._sdk,
            worker_channel_factory=self._channel, child_environment_factory=self._environment,
            runtime_launch_custody=app._agent_runtime_launch_custody,
            actor_host_fallback=getattr(actor_custody, "standalone_actor_host_registry", None),
            python_delivery_gate=getattr(delivery_hooks, "python_worker_delivery_gate", None),
            recorded_codex_versions=getattr(delivery_hooks, "recorded_codex_versions", None),
        )

    def _channel(self, spec):
        app = self.app
        actor = app._canonical_harness_uri(spec.name, spec)
        context = app._agent_session_domains.agent.prepare_runtime_context(
            actor, spec.harness, spec.cwd, None, legacy_reporter=lambda *_: None)
        return build_worker_channel(
            actor=actor, session_ref=uuid4().hex if spec.headless else spec.session_ref or str(uuid4()),
            node_id=app.node_id, owner=app.owner, mobe_home=app.mobe_home, state_dir=app.state_dir,
            runtime_context=context)

    def _environment(self, spec, channel):
        app = self.app
        if spec.model_binding is None:
            return compose_daemon_worker_launch(registry=app._agent_registry, mobe_home=app.mobe_home, spec=spec,
                                                channel=channel, environ=os.environ, app=app)
        return compose_worker_child_launch(
            registry=app._agent_registry, mobe_home=app.mobe_home, channel=channel, environ=os.environ,
            agent_name=spec.name, harness=spec.harness, model_execution=ModelExecution(spec.model, GATEWAY))

    def _sdk(self, spec):
        channel = self.launcher._worker_channel_for(spec)
        client = IsolatedAgentSdkClient(
            spec, worker_command=("/made/up/worker",), worker_channel=channel, process_group=SimpleNamespace(),
            complete_launch=self.launcher._complete_launch_for(spec, channel))
        self.background.append((client.command, dict(client._env), client.options.get("model")))
        return _Worker()

    def create(self, *, signed_in=True, **fields):
        self.app.handle("agent.create", {"name": "worker", "harness": "claude", "cwd": str(self.folder), **fields})
        if signed_in:
            self.app.handle("agent.provider.login", {
                "actor": "worker", "provider": "claude",
                "files": _files((SIGN_IN, b'{"claudeAiOauth":{"accessToken":"made-up"}}'))})

    def give_key(self):
        registry = self.app._agent_registry
        self.app.handle("agent.create", {"name": "keeper"})
        AgentSecretStore(Path(registry.home_receipt("keeper").path)).set(
            service="vendor", field="DEEPSEEK_API_KEY", value=KEY, actor="user:probe", via="cli", at_ms=1)
        registry.grant_secret("worker", grant_id="vendor", source="agent-shared", entry_id="vendor",
                              field_name="DEEPSEEK_API_KEY", environment_names=("DEEPSEEK_API_KEY",), revision=1, owner_actor="keeper")

    def start(self, mode, **fields):
        return self.app.handle("agent.start", {
            "name": "worker", "harness": "claude", "mode": mode, "cwd": str(self.folder), **fields})

    def shown(self):
        answer = self.app.handle("agent.list", {})
        row = next(row for row in answer["agents"] if row["actor"].split(":")[-1] == "worker" or
                   row.get("displayName") == "worker")
        text = render_agent_list({"agents": [row]})
        return row, [line.strip() for line in text.splitlines() if "provider" in line.lower()]

    def given(self):
        """What the one launch was told about its model provider."""

        if self.background:
            (command, env, model), = self.background
        else:
            (command, options), = self.supervisor.launches
            env, model = options["env"], None
            if "--model" in command:
                model = command[command.index("--model") + 1]
        config = Path(env["CLAUDE_CONFIG_DIR"])
        settings = config / "settings.json"
        return SimpleNamespace(
            command=command, env=env, model=model, url=env.get("ANTHROPIC_BASE_URL"),
            tokens={name: env[name] for name in TOKENS if env.get(name)},
            sign_in=(config / SIGN_IN).exists(), config=config,
            settings=json.loads(settings.read_bytes()) if settings.is_file() else {},
            own=config.is_relative_to(Path(self.app._agent_registry.home_receipt("worker").path)),
        )

    def report(self, case, result=None):
        row, text = self.shown()
        given = self.given()
        notice = {"warnings": (result or {}).get("warnings"), "startupFailure": row.get("startupFailure")}
        print("ROW " + json.dumps({
            "case": case, "agent.list": [row.get("provider"), row.get("model")], "cli": text, "notice": notice,
            "program": {"url": given.url, "tokens": sorted(given.tokens), "model": given.model,
                        "claude sign-in in its folder": given.sign_in, "folder is the Agent's": given.own,
                        "vendor named anywhere": _names_vendor(given)},
        }, ensure_ascii=False))
        return row, text, given, notice


def _names_vendor(given):
    return VENDOR in json.dumps([list(map(str, given.command)), given.env, given.settings]).lower()


@pytest.fixture
def rig(app, pinned_binary, lifecycle_host, tmp_path_factory, monkeypatch):
    for name in tuple(os.environ):
        if name.startswith(("ANTHROPIC_", "CLAUDE", "DEEPSEEK_", "MOBE_ANTHROPIC", "MOBE_OPENAI")):
            monkeypatch.delenv(name)
    user = tmp_path_factory.mktemp("user")
    monkeypatch.setenv("HOME", str(user))
    rig = Rig(app, tmp_path_factory.mktemp("work"))
    lifecycle_host(rig.launcher.start, automatic_restore_allowed=rig.connector.automatic_restore_allowed)
    try:
        yield rig
    finally:
        rig.connector.close()


def _claude_runs_on_its_own_sign_in(row, text, given, notice):
    assert row["provider"] == VENDOR and any(VENDOR in line for line in text)
    assert given.url is None and not given.tokens and not _names_vendor(given)
    assert given.sign_in and given.own
    assert not notice["warnings"] and not notice["startupFailure"]


def test_one_a_wake_after_the_provider_changed(rig):
    app = rig.app
    rig.create()
    assert app.agents.record_activity("worker") is True
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        "claude", "worker", False, member="worker", cwd=str(rig.folder), command=("/fake/bin/claude",)))
    app._pac_graph_authority = SimpleNamespace(restore_facts=lambda _: PacRestoreFacts(), close=lambda *_: True)
    app._inbox.pending_messages = lambda _: ()
    later = int(time.time() * 1000) + 17 * HOUR_MS
    app._restore_now_ms = lambda: later
    stored, = app.desired_state.load().harnesses
    assert not app._classify_activity_restore_specs((stored,))
    assert app.agents.projection("worker").restore_disposition is not None
    app.handle("agent.create", {"name": "worker", "existing": "reuse", "harness": "claude",
                                "runtime": "interactive", "provider": VENDOR})

    assert app._wake_dormant_agent("worker", reason="pending-work")

    _claude_runs_on_its_own_sign_in(*rig.report("1 wake after the provider changed"))


def test_two_a_start_by_hand_without_naming_the_saved_provider(rig):
    rig.create(provider=VENDOR)

    result = rig.start("interactive")

    _claude_runs_on_its_own_sign_in(*rig.report("2 terminal start, provider only saved", result))


def test_three_a_terminal_start_that_names_the_provider(rig):
    rig.create()

    result = rig.start("interactive", provider=VENDOR)

    _claude_runs_on_its_own_sign_in(*rig.report("3 terminal start, provider named", result))


@pytest.mark.parametrize("signed_in", [True, False], ids=["signed-in", "not-signed-in"])
def test_four_a_terminal_with_a_magpie_model(rig, signed_in):
    rig.create(signed_in=signed_in)
    agent, store = rig.app.agents.require("worker"), rig.app.desired_state.model_binding_store
    choice = logical_configuration(agent.uri, {"model": "group/work", "mode": "interactive", "harness": "claude"})
    asked = store.prepare(agent.agent_id, agent.uri, "probe", 0, choice.to_json())
    store.finalize(agent.agent_id, agent.uri, "probe", asked.request_digest, 0)
    binding = store.status(agent.agent_id, agent.uri).binding
    spec = HarnessLaunchSpec(
        "claude", "worker", False, member="worker", cwd=str(rig.folder), command=("/fake/bin/claude",),
        model="group/work", model_binding={"bindingRef": binding.binding_ref,
                                           "bindingRevision": binding.binding_revision})
    rig.app.desired_state.upsert_harness(spec)

    rig.launcher.start(spec)

    *_, given, _ = rig.report(f"4 terminal, Magpie model, signed in={signed_in}")
    assert given.url == GATEWAY and given.tokens == {"ANTHROPIC_AUTH_TOKEN": "magpie"}
    assert not given.sign_in and given.own
    assert given.settings["model"] == "group/work"
    assert given.settings["env"]["ANTHROPIC_BASE_URL"] == GATEWAY


def test_five_a_background_start_with_a_sign_in_and_a_provider_is_refused(rig):
    rig.create(signed_in=True)
    rig.give_key()

    with pytest.raises(DaemonRequestError) as refusal:
        rig.start("headless", provider=VENDOR)

    print("ROW " + json.dumps({"case": "5 background, provider named, signed in=True", "code": refusal.value.code,
                               "text": str(refusal.value), "agent.list": rig.app.agents.require("worker").provider},
                              ensure_ascii=False))
    assert not rig.background


def test_five_a_background_start_that_names_the_provider(rig):
    rig.create(signed_in=False)
    rig.give_key()

    result = rig.start("headless", provider=VENDOR)

    row, _, given, _ = rig.report("5 background, provider named, signed in=False", result)
    assert row["provider"] == VENDOR
    assert VENDOR in given.url and given.tokens == {"ANTHROPIC_AUTH_TOKEN": KEY}
    assert not given.sign_in


def test_six_a_background_start_without_a_sign_in_is_refused(rig):
    rig.create(signed_in=False)

    with pytest.raises(DaemonRequestError) as refusal:
        rig.start("headless")

    print("ROW " + json.dumps({"case": "6 background, not signed in", "code": refusal.value.code,
                               "text": str(refusal.value)}, ensure_ascii=False))
    assert not rig.background


def test_seven_a_terminal_start_without_a_sign_in_starts_and_says_nothing(rig):
    rig.create(signed_in=False)

    result = rig.start("interactive")

    row, _, given, notice = rig.report("7 terminal, not signed in", result)
    print("ROW " + json.dumps({"case": "7 run state", "runState": row.get("runState"), "start": result}, default=str,
                              ensure_ascii=False))
    assert not given.sign_in and not given.tokens
    assert not notice["warnings"] and not notice["startupFailure"]


@pytest.mark.parametrize("status", [("blocked", "auth"), ("blocked", None), ("idle", None)])
def test_eight_what_is_shown_when_the_terminal_host_reports_a_wait_for_sign_in(status):
    state, kind = status
    facts = replace(RunFacts(), terminal_observed=True, terminal_status=state, terminal_status_kind=kind,
                    known=True, running=True)

    derived = derive_run_state(facts, RunPolicy(), now_ms=1, monotonic_ms=1)

    print("ROW " + json.dumps({"case": f"8 host reports {state}/{kind}", "state": derived["state"],
                               "reason": derived["reason"], "cli": format_run_state(derived)}, ensure_ascii=False))
    assert (derived["reason"] == "auth-wait") is (kind == "auth")
    assert "auth" not in format_run_state(derived)
