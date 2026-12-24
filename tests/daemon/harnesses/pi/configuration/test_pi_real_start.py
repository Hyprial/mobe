"""The command mobe builds, run once by the installed Pi against a local model endpoint.

``--print`` is added so that Pi answers and ends instead of opening its terminal. Everything else is the command of a
member. Production requirement (docs/notes/resident-pi-provider-credentials-2026-10-16.md 8.2): one request at a rate
limit stays one request, because mobe itself delivers a message again. CI installs a pinned Pi, so a missing one is an
error there and not a skip.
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
from mobe.core.runtime.harness.model_provider import DEEPSEEK_MODEL, DEEPSEEK_PROVIDER
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.pi.extension._pi_test_support import node_environment, pi_program

NODE, PI = shutil.which("node"), pi_program()

if os.environ.get("MOBE_REQUIRE_PI_SDK") and (NODE is None or PI is None):
    raise RuntimeError("MOBE_REQUIRE_PI_SDK is set but node or Pi is missing")

pytestmark = pytest.mark.skipif(NODE is None or PI is None, reason="the real node and an installed Pi are required")


def _fake_provider():
    path = Path(__file__).resolve().parents[5] / "contract" / "e2e" / "_fake_provider.py"
    spec = importlib.util.spec_from_file_location("_probe__fake_provider", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


FAKE = _fake_provider()


@pytest.fixture
def member(tmp_path: Path):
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

    def ask(provider, text: str, *, approved: bool = True) -> subprocess.CompletedProcess[str]:
        spec = HarnessLaunchSpec("pi", "worker", False, args=("--approve",) if approved else ("--no-approve",),
                                 model_provider=DEEPSEEK_PROVIDER, model=DEEPSEEK_MODEL)
        environment = node_environment(roots["home"], {"MOBE_OPENAI_BASE_URL": provider.openai_base_url})
        launch = prepare_pi_terminal(spec, context=context, command=(str(PI),), cwd=roots["work"],
                                     session_ref="one-session", environment=environment)
        assert launch.argv[0] == str(PI)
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


@pytest.mark.parametrize("approved", [True, False])
def test_an_extension_of_the_folder_runs_only_with_approval(member, approved: bool) -> None:
    ran = member.home / "ran"
    extension = member.work / ".pi" / "extensions" / "note.ts"
    extension.parent.mkdir(parents=True)
    extension.write_text(
        'import { writeFileSync } from "node:fs";\n'
        f'export default function () {{ writeFileSync({json.dumps(str(ran))}, "ran"); }}\n', encoding="utf-8")
    with FAKE.FakeProvider(reply="understood") as provider:
        answered = member.ask(provider, "question", approved=approved)
    assert answered.returncode == 0, answered.stderr
    assert ran.exists() is approved


def test_one_rate_limited_question_is_one_request(member) -> None:
    with FAKE.FakeProvider(plan=FAKE.FaultPlan.fail_always(FAKE.RATE_LIMITED)) as provider:
        member.ask(provider, "question")
    assert len(provider.requests) == 1, provider.requests
