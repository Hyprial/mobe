"""Run mobe's command with the installed Pi and the minimum supported Pi against a local model endpoint.

``--print`` is added so that Pi answers and ends instead of opening its terminal. Everything else is the command of a
member. Production requirement (docs/notes/resident-pi-provider-credentials-2026-10-16.md 8.2): one request at a rate
limit stays one request, because mobe itself delivers a message again.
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
from mobe.core.runtime.harness.model_provider import DEEPSEEK_MODEL, DEEPSEEK_PROVIDER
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

    def ask(provider, text: str, *, approved: bool | None = True) -> subprocess.CompletedProcess[str]:
        spec = HarnessLaunchSpec("pi", "worker", False, args={True: ("--approve",), False: ("--no-approve",), None: ()}[approved],
                                 model_provider=DEEPSEEK_PROVIDER, model=DEEPSEEK_MODEL)
        environment = node_environment(roots["home"], {"MOBE_OPENAI_BASE_URL": provider.openai_base_url})
        launch = prepare_pi_terminal(spec, context=context, command=(str(pi),), cwd=roots["work"],
                                     session_ref="one-session", environment=environment)
        assert launch.argv[0] == str(pi)
        return subprocess.run(
            [str(NODE), *launch.argv, "--print", text], cwd=launch.cwd, stdin=subprocess.DEVNULL, capture_output=True,
            env={**environment, **launch.environment, "PI_TELEMETRY": "0"}, encoding="utf-8", timeout=90, check=False)

    return SimpleNamespace(ask=ask, **roots)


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


def test_one_rate_limited_question_is_one_request(member) -> None:
    with FAKE.FakeProvider(plan=FAKE.FaultPlan.fail_always(FAKE.RATE_LIMITED)) as provider:
        member.ask(provider, "question")
    assert len(provider.requests) == 1, provider.requests
