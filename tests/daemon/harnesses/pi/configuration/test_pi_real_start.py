"""Run mobe's command with the installed Pi and the minimum supported Pi against a local model endpoint.

``--print`` is added so that Pi answers and ends instead of opening its terminal. Everything else is the command of a
member. Under the 1B native-settings ruling (#2827):
- On a cold start with no ``models.json``, mobe writes neither ``models.json`` nor ``settings.json`` and Pi resolves
  built-in providers/models natively (while unconfigured custom providers fail).
- Local-endpoint non-gateway cases explicitly pre-seed ``PI_CODING_AGENT_DIR/models.json`` as user native config (not
  cold-start proof) and verify mobe preserves both ``models.json`` and ``settings.json`` byte-for-byte.
- Pinned gateway launches use only the isolated binding root prepared by ``gateway_roots``.
Windows CI installs one Pi version, so the minimum-version cases require an explicit prefix on Windows.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.harness.pi.interface import prepare_pi_terminal
from mobe.core.edge.adapters.harness.pi.program import LOWEST_VERSION
from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, CompleteChildEnvironment
from mobe.core.runtime.harness.model_provider import DEEPSEEK_MODEL, DEEPSEEK_PROVIDER, pi_model_definitions
from mobe.core.runtime.ports import ModelExecution
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.pi.extension._pi_test_support import node_environment, pi_program

NODE = shutil.which("node")


def _fake_provider():
    path = Path(__file__).resolve().parents[5] / "contract" / "e2e" / "_fake_provider.py"
    spec = importlib.util.spec_from_file_location("_probe__fake_provider", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


FAKE = _fake_provider()


@pytest.fixture(params=["installed", "lowest"])
def member(tmp_path: Path, request):
    require_sdk = "MOBE_REQUIRE_PI_SDK" in os.environ
    if request.param == "lowest":
        prefix = os.environ.get("MOBE_TEST_PI_MINIMUM_PREFIX")
        if prefix is None:
            if sys.platform == "win32":
                pytest.skip("Windows CI installs one Pi version and MOBE_TEST_PI_MINIMUM_PREFIX is not set")
            if require_sdk:
                pytest.fail("MOBE_REQUIRE_PI_SDK is set but MOBE_TEST_PI_MINIMUM_PREFIX is missing")
            pytest.skip("MOBE_TEST_PI_MINIMUM_PREFIX is not set")
        assert prefix, "MOBE_TEST_PI_MINIMUM_PREFIX is empty"
        pi = Path(prefix).resolve() / "bin" / "pi"
        assert pi.is_file(), f"No Pi program at {pi} from MOBE_TEST_PI_MINIMUM_PREFIX"
    else:
        pi = pi_program()
    if NODE is None or pi is None:
        if require_sdk or request.param == "lowest":
            pytest.fail("The real node and an installed Pi are required")
        pytest.skip("The real node and an installed Pi are required")

    base = tmp_path.resolve()
    roots = {name: base / name for name in ("work", "projection", "native", "sessions", "home")}
    for folder in roots.values():
        folder.mkdir(mode=0o700)
    subprocess.run(["git", "init", "-q", str(roots["work"])], check=True)
    (roots["native"] / "auth.json").write_text(
        json.dumps({DEEPSEEK_PROVIDER: {"type": "api_key", "key": "sk-test-not-real"}}), encoding="utf-8")
    context = SimpleNamespace(harness="pi", roots=SimpleNamespace(
        workspace_root=roots["work"], projection_root=roots["projection"], native_root=roots["native"],
        session_root=roots["sessions"], agent_home=roots["home"],
    ), environment=lambda: {"HOME": str(roots["home"]), "PI_CODING_AGENT_DIR": str(roots["native"])})
    if request.param == "lowest":
        version = subprocess.run(
            [str(NODE), str(pi), "--version"], cwd=roots["work"], stdin=subprocess.DEVNULL, capture_output=True,
            env=node_environment(roots["home"], {**context.environment(), "PI_TELEMETRY": "0"}),
            encoding="utf-8", timeout=10, check=True,
        ).stdout.strip()
        assert version == ".".join(map(str, LOWEST_VERSION)), (pi, version)

    def seed_native_models(provider) -> Path:
        models_file = roots["native"] / "models.json"
        seeded = json.dumps({"providers": pi_model_definitions({"MOBE_OPENAI_BASE_URL": provider.openai_base_url})})
        models_file.write_text(seeded, encoding="utf-8")
        return models_file

    def ask_with_native_models(provider, text: str, *, approved: bool | None = True) -> subprocess.CompletedProcess[str]:
        spec = HarnessLaunchSpec("pi", "worker", False, args={True: ("--approve",), False: ("--no-approve",), None: ()}[approved],
                                 model_provider=DEEPSEEK_PROVIDER, model=DEEPSEEK_MODEL)
        models_file = seed_native_models(provider)
        before_models = models_file.read_bytes()
        settings_file = roots["native"] / "settings.json"
        before_settings = settings_file.read_bytes() if settings_file.exists() else None
        environment = node_environment(roots["home"])
        launch = prepare_pi_terminal(spec, context=context, command=(str(pi),), cwd=roots["work"],
                                     session_ref="one-session", environment=environment)
        assert launch.argv[0] == str(pi)
        assert models_file.read_bytes() == before_models
        after_settings = settings_file.read_bytes() if settings_file.exists() else None
        assert after_settings == before_settings
        return subprocess.run(
            [str(NODE), *launch.argv, "--print", text], cwd=launch.cwd, stdin=subprocess.DEVNULL, capture_output=True,
            env={**environment, **launch.environment, "PI_TELEMETRY": "0"}, encoding="utf-8", timeout=90, check=False)

    def ask_gateway(provider, text: str) -> tuple[object, subprocess.CompletedProcess[str]]:
        spec = HarnessLaunchSpec(
            "pi", "worker", False, args=("--approve",), model="group/work",
            model_binding={"bindingRef": "real-pi", "bindingRevision": 1},
        )
        environment = node_environment(roots["home"])
        gateway_launch = ChildEnvironmentLaunch(
            CompleteChildEnvironment((("MOBE_AGENT_DIR", str(roots["home"])),)),
            "worker",
            model_execution=ModelExecution("group/work", provider.anthropic_base_url),
        )
        launch = prepare_pi_terminal(spec, context=context, command=(str(pi),), cwd=roots["work"],
                                     session_ref="gateway-session", environment=environment,
                                     gateway_launch=gateway_launch)
        result = subprocess.run(
            [str(NODE), *launch.argv, "--print", text], cwd=launch.cwd, stdin=subprocess.DEVNULL, capture_output=True,
            env={**environment, **launch.environment, "PI_TELEMETRY": "0"}, encoding="utf-8", timeout=90, check=False)
        return launch, result

    return SimpleNamespace(
        ask=ask_with_native_models, ask_gateway=ask_gateway, context=context, pi=pi, **roots,
    )


def test_cold_start_without_models_json_uses_builtin_catalog_and_refuses_unknown_provider(member) -> None:
    environment = node_environment(member.home)
    spec = HarnessLaunchSpec(
        "pi", "worker", False, args=("--approve",),
        model_provider=DEEPSEEK_PROVIDER, model=DEEPSEEK_MODEL,
    )
    launch = prepare_pi_terminal(
        spec, context=member.context, command=(str(member.pi),), cwd=member.work,
        session_ref="cold-session", environment=environment,
    )
    assert not (member.native / "models.json").exists()
    assert not (member.native / "settings.json").exists()
    listed = subprocess.run(
        [str(NODE), str(member.pi), "--offline", "--list-models", DEEPSEEK_PROVIDER],
        cwd=launch.cwd, stdin=subprocess.DEVNULL, capture_output=True,
        env={**environment, **launch.environment, "PI_TELEMETRY": "0"}, encoding="utf-8", timeout=30, check=False,
    )
    assert listed.returncode == 0, listed.stderr
    assert DEEPSEEK_MODEL in listed.stdout
    unknown_spec = HarnessLaunchSpec(
        "pi", "worker", False, args=("--approve",),
        model_provider="unconfigured-provider", model="custom-model",
    )
    unknown_launch = prepare_pi_terminal(
        unknown_spec, context=member.context, command=(str(member.pi),), cwd=member.work,
        session_ref="cold-unknown", environment=environment,
    )
    refused = subprocess.run(
        [str(NODE), *unknown_launch.argv, "--print", "question"],
        cwd=unknown_launch.cwd, stdin=subprocess.DEVNULL, capture_output=True,
        env={**environment, **unknown_launch.environment, "PI_TELEMETRY": "0"}, encoding="utf-8", timeout=30, check=False,
    )
    assert refused.returncode != 0
    assert "Unknown provider" in (refused.stderr + refused.stdout)


def test_two_starts_are_one_conversation_with_the_folders_instructions(member) -> None:
    (member.work / "AGENTS.md").write_text("The word is quince.", encoding="utf-8")
    with FAKE.FakeProvider(reply="understood") as provider:
        first = member.ask(provider, "first question")
        second = member.ask(provider, "second question")
    assert (first.returncode, second.returncode) == (0, 0), (first.stderr, second.stderr)
    assert "understood" in first.stdout
    one, two = map(json.dumps, provider.request_bodies)
    assert "The word is quince." in one and DEEPSEEK_MODEL in one
    assert "first question" in two and "second question" in two
    session, = member.sessions.glob("*_one-session.jsonl")
    assert json.loads(session.read_text(encoding="utf-8").splitlines()[0])["cwd"] == str(member.work)


@pytest.mark.parametrize("approved", [True, False, None], ids=["approved", "not approved", "nothing said"])
def test_an_extension_of_the_folder_runs_only_with_approval(member, approved: bool | None) -> None:
    ran = member.home / "ran"
    extension = member.work / ".pi" / "extensions" / "note.ts"
    extension.parent.mkdir(parents=True)
    extension.write_text(
        'import { writeFileSync } from "node:fs";\n'
        f'export default function () {{ writeFileSync({json.dumps(str(ran))}, "ran"); }}\n', encoding="utf-8")
    with FAKE.FakeProvider(reply="understood") as provider:
        answered = member.ask(provider, "question", approved=approved)
    assert answered.returncode == 0, answered.stderr
    assert ran.exists() is (approved is True)


@pytest.mark.parametrize(("max_retries", "expected_requests"), [(0, 1), (1, 2)])
def test_native_retry_settings_are_preserved_without_mobe_writes(
    member, max_retries: int, expected_requests: int
) -> None:
    settings_file = member.native / "settings.json"
    raw = json.dumps({
        "retry": {"enabled": True, "baseDelayMs": 1, "maxRetries": max_retries, "provider": {"maxRetries": 0}},
    })
    settings_file.write_text(raw, encoding="utf-8")
    with FAKE.FakeProvider(plan=FAKE.FaultPlan.fail_always(FAKE.RATE_LIMITED)) as provider:
        answered = member.ask(provider, "question")
    assert answered.returncode == 1
    assert answered.stderr.strip()
    assert settings_file.read_text(encoding="utf-8") == raw
    assert len(provider.requests) == expected_requests, provider.requests


def test_gateway_bound_start_uses_only_isolated_binding_root(member) -> None:
    with FAKE.FakeProvider(reply="understood") as provider:
        launch, answered = member.ask_gateway(provider, "gateway question")
    assert answered.returncode == 0, answered.stderr
    assert "understood" in answered.stdout
    isolated_native = Path(launch.environment["PI_CODING_AGENT_DIR"])
    assert isolated_native.is_relative_to(member.home) and isolated_native != member.native
    assert not (member.native / "settings.json").exists()
    assert json.loads((isolated_native / "settings.json").read_text(encoding="utf-8")) == {
        "defaultProvider": "magpie", "defaultModel": "group/work",
    }
    session, = launch.session_root.glob("*_gateway-session.jsonl")
    assert json.loads(session.read_text(encoding="utf-8").splitlines()[0])["cwd"] == str(member.work)
