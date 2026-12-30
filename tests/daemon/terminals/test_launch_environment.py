"""Every Agent terminal gets the provider variables that mobe states, and no others.

The fake hc server records the request. The recorded command is then run for real with other variables beside the
stated ones. The program at the end of the command prints what it got. All values are invented. No Agent program runs:
the four programs are names in the command, or a stand-in where the real connectors prepare the start.
"""

import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tomllib
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.terminals.agents import HcAgentTerminals
from mobe.core.app.terminals.supervisor import environment as environment_module
from mobe.core.app.terminals.supervisor.naming import member_terminal_name
from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, CompleteChildEnvironment
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.protocol.common import HarnessStartError
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports import AgentCommand, MemberTerminalKey, ModelExecution
from mobe.error import codes
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.interactive.claude_connector.test_production import rig as rig
from tests.daemon.inbox.authority.full_writer.support import authority as authority
from tests.daemon.terminals.fake_hc.server import FakeHcServer, fake_hc_endpoint
from tests.daemon.terminals.supervisor.test_supervisor_lifecycle import _lock

ROOT = Path(__file__).resolve().parents[3]
LOCAL = ("127.0.0.1", "localhost", "::1")
MAGPIE = "http://127.0.0.1:3425"
STORED = "invented-stored-value"
PROVIDER = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "ANTHROPIC_CUSTOM_HEADERS",
    "ANTHROPIC_PROFILE", "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_VERTEX_PROJECT_ID", "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_SUBAGENT_MODEL", "AWS_BEARER_TOKEN_BEDROCK",
    "CLAUDE_CODE_AUTO_MODE_MODEL", "CLAUDE_CODE_WEB_SEARCH_MODEL", "AGY_LLM_GATEWAY_MODELS",
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_ORGANIZATION", "OPENAI_FEDERATION_RULE_ID", "CODEX_API_KEY",
    "CODEX_ACCESS_TOKEN", "CODEX_OSS_BASE_URL",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GEMINI_BASE_URL", "GOOGLE_GENAI_USE_VERTEXAI", "AGY_ADC_AUTH",
    "DEEPSEEK_API_KEY", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_BASE_URL", "GOOGLE_CLOUD_API_KEY", "LLAMA_BASE_URL",
    "COPILOT_GITHUB_TOKEN", "QWEN_TOKEN_PLAN_TEAM_API_KEY",
    "MOBE_OPENAI_BASE_URL", "MOBE_ANTHROPIC_BASE_URL", "MAGPIE_BASE_URL",
)
OTHER = {
    "EDITOR": "vi", "COMPANY_SETTING": "two words", "EMPTY_SETTING": "", "GH_TOKEN": "tool", "HTTPS_PROXY": "http://proxy.example:1",
    "AWS_ACCESS_KEY_ID": "tool", "AWS_SECRET_ACCESS_KEY": "tool", "AWS_PROFILE": "tool", "CLOUDFLARE_API_KEY": "tool",
    "GOOGLE_APPLICATION_CREDENTIALS": "/tool.json",
}
BESIDE = {
    "PATH": "/usr/bin:/bin", **OTHER, **{name: "beside" for name in PROVIDER},
    "MAGPIE_URL": "http://127.0.0.1:1", "NO_PROXY": "beside.example", "no_proxy": "beside.example",
}
CASES = {
    "claude": ({}, {"ANTHROPIC_API_KEY": STORED}, {
        "ANTHROPIC_BASE_URL": MAGPIE, "ANTHROPIC_AUTH_TOKEN": "magpie", "ANTHROPIC_DEFAULT_OPUS_MODEL": "one"}),
    "codex": ({}, {"OPENAI_API_KEY": STORED}, {"MOBE_OPENAI_BASE_URL": f"{MAGPIE}/v1"}),
    "pi": ({}, {"DEEPSEEK_API_KEY": STORED}, {"MOBE_OPENAI_BASE_URL": f"{MAGPIE}/v1"}),
    "agy": ({}, {"GEMINI_API_KEY": STORED}, {"GOOGLE_GEMINI_BASE_URL": MAGPIE}),
}
PRINT = "import json, os; print(json.dumps(dict(os.environ)))"
BOUND = "http://127.0.0.1:9876"
KEY = MemberTerminalKey("a", "m", "tui")


@pytest.fixture
def desk(tmp_path_factory):
    home = tmp_path_factory.mktemp("hc")
    server = FakeHcServer(fake_hc_endpoint(home / "state" / "hc" / "core" / "hc.sock"))
    opened = []

    def ask(argv, env, passthrough=None, start=None):
        supervisor = PrivateCoreSupervisor(
            home, lock=_lock(), source_env={"HOME": "/host", "PATH": "/bin"}, passthrough_env=passthrough)
        opened.append(supervisor)
        if start is None:
            supervisor.ensure_running_and_run_terminal(
                argv, agent_id="a", member="m", role="tui", spec_digest="digest", env=env)
        else:
            start(supervisor)
        return [frame["params"] for frame in server.frames if frame.get("method") == "terminal.run"][-1]

    yield ask
    for supervisor in opened:
        supervisor.close_for_daemon_shutdown()
    server.close()


def got(request):
    """What the program prints when the recorded command runs with other variables beside the stated ones."""
    done = subprocess.run(
        request["argv"], env={**BESIDE, **(request.get("env") or {})}, capture_output=True, text=True, check=True, timeout=30)
    return json.loads(done.stdout)


@pytest.mark.parametrize("case", (0, 1, 2), ids=("nothing", "stored-key", "magpie-model"))
@pytest.mark.parametrize("program", CASES)
def test_only_the_stated_provider_variables_arrive(desk, program, case):
    stated = CASES[program][case]
    command = [sys.executable, "-c", PRINT, program, "--flag", "two words"]
    request = desk(command, {"HOME": "/agent", **stated}, {"MAGPIE_URL": MAGPIE, "NO_PROXY": "127.0.0.1"})
    seen = got(request)

    assert {name: seen[name] for name in (*PROVIDER, "HOME") if name in seen} == {"HOME": "/agent", **stated}
    assert {name: seen.get(name) for name in OTHER} == OTHER
    assert seen["MAGPIE_URL"] == MAGPIE
    assert seen["NO_PROXY"] == seen["no_proxy"] == ",".join(LOCAL)
    assert request["argv"][-len(command):] == command
    assert request["name"] == member_terminal_name("a", "m", "tui")


@pytest.mark.parametrize("program", CASES)
def test_the_command_carries_names_and_no_value(desk, program):
    values = {name: f"invented-{number}" for number, name in enumerate(CASES[program][1] | CASES[program][2])}
    request = desk([program, "--flag"], values, {"MAGPIE_URL": MAGPIE, "NO_PROXY": "host.example"})

    words = request["argv"]
    assert words[-2:] == [program, "--flag"]
    assert "ANTHROPIC_MODEL" in words
    assert not set(values).intersection(words)
    assert not [word for word in words for value in (*values.values(), MAGPIE, "host.example") if value in word]
    assert values.items() <= (request.get("env") or {}).items()


def test_a_workflow_start_gets_the_same(desk):
    command = AgentCommand((sys.executable, "-c", PRINT), "/", {"OPENAI_API_KEY": STORED})
    seen = got(desk(None, None, start=lambda supervisor: HcAgentTerminals(supervisor).start(KEY, command)))

    assert {name: seen[name] for name in PROVIDER if name in seen} == {"OPENAI_API_KEY": STORED}


def test_without_stated_addresses_only_the_local_hosts_are_set(desk):
    seen = got(desk([sys.executable, "-c", PRINT], None))

    assert "MAGPIE_URL" not in seen
    assert seen["NO_PROXY"] == seen["no_proxy"] == ",".join(LOCAL)


@pytest.mark.parametrize("name", ("NO_PROXY", "no_proxy"))
def test_the_hosts_given_for_this_start_stay_beside_the_local_ones(desk, name):
    seen = got(desk([sys.executable, "-c", PRINT], {name: "company.example,localhost"}, {"NO_PROXY": "core.example"}))

    assert seen["NO_PROXY"] == seen["no_proxy"] == "company.example,localhost,127.0.0.1,::1"


def test_the_hosts_of_both_spellings_are_kept(desk):
    seen = got(desk([sys.executable, "-c", PRINT], {"NO_PROXY": "one.example", "no_proxy": "two.example"}))

    assert seen["NO_PROXY"] == seen["no_proxy"] == ",".join(("one.example", "two.example", *LOCAL))


def test_a_program_path_with_an_equals_sign_still_starts(desk, tmp_path):
    program = tmp_path / "a=b" / "program"
    program.parent.mkdir()
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    program.chmod(0o700)
    seen = got(desk([str(program), "-c", PRINT, "two words"], {"OPENAI_API_KEY": STORED}))

    assert {name: seen[name] for name in PROVIDER if name in seen} == {"OPENAI_API_KEY": STORED}


@pytest.mark.parametrize("there", (False, True), ids=("gone", "not-executable"))
def test_a_program_that_cannot_be_run_is_refused_before_anything_starts(desk, tmp_path, there):
    program = tmp_path / "program"
    if there:
        program.write_text("#!/bin/sh\n", encoding="utf-8")
        program.chmod(0o600)

    with pytest.raises(FileNotFoundError, match=f"cannot be run: {re.escape(str(program))}$"):
        desk([str(program), "--flag"], None)


@pytest.mark.parametrize("program", CASES)
def test_a_program_that_is_gone_is_reported_with_how_to_get_it(desk, tmp_path, program):
    launcher = HarnessLauncher(
        interactive_connectors={program: lambda spec, *_: desk(list(spec.command), None)},
        python_delivery_gate=python_worker_delivery_gate)

    with pytest.raises(HarnessStartError) as caught:
        launcher.start(HarnessLaunchSpec(program, "worker", False, member="m", command=(str(tmp_path / program),)))

    assert caught.value.code == codes.HARNESS_BINARY_MISSING
    assert isinstance(caught.value.__cause__, FileNotFoundError)
    assert f"{program} binary not found" in str(caught.value) and "install it" in str(caught.value)


@pytest.fixture
def bound(rig, desk, tmp_path):
    """Starts a member with a bound Magpie model through the launcher and its connector; answers what arrives.

    The stored row only proves that the start still owns the member, so it needs no reference to a saved binding.
    """

    top = tmp_path.resolve()
    program = top / "program"
    program.write_text(
        f'#!/bin/sh\ntest "$1" = --version && exit 1\nexec "{sys.executable}" -c \'{PRINT}\' "$@"\n', encoding="utf-8")
    program.chmod(0o700)
    folders = {name: top / name for name in (
        "agent_home", "tool_home", "native_root", "projection_root", "session_root", "workspace_root")}
    for folder in folders.values():
        folder.mkdir(mode=0o700)
    home, native = str(folders["tool_home"]), str(folders["native_root"])
    given = {"PATH": "/usr/bin:/bin", "HOME": home, "MOBE_AGENT_DIR": str(folders["agent_home"])}

    def start(harness):
        own = {"codex": {"CODEX_HOME": native}, "pi": {"PI_CODING_AGENT_DIR": native}}.get(harness, {})
        context = SimpleNamespace(
            harness=harness, roots=SimpleNamespace(**folders), environment=lambda: {"HOME": home, **own})
        spec = replace(rig.spec, harness=harness, command=(str(program),), model="group/work",
                       model_binding={"bindingRef": "first", "bindingRevision": 1})
        rig.desired.upsert_harness(replace(spec, model_binding=None))
        rig.app._agent_runtime_launch_custody = lambda _: nullcontext()
        connector, _ = rig.boot(harness, context)
        launcher = HarnessLauncher(
            interactive_connectors={harness: connector}, python_delivery_gate=python_worker_delivery_gate,
            worker_channel_factory=lambda spec: build_worker_channel(
                actor="agent:owner:node:worker", session_ref=str(uuid4()), mobe_home=rig.app.mobe_home,
                state_dir=rig.app.state_dir, runtime_context=context),
            child_environment_factory=lambda spec, channel: ChildEnvironmentLaunch(
                CompleteChildEnvironment(tuple({**given, **own}.items())), channel.actor, runtime_context=context,
                model_execution=ModelExecution(spec.model, BOUND)))
        launcher.start(spec)
        argv, options = rig.host.launches[-1]
        request = desk(argv, options["env"])
        assert request["argv"][-len(argv):] == list(argv)
        return list(argv), got(request)

    return start


def test_a_bound_model_reaches_claude_with_its_address(bound):
    _, seen = bound("claude")

    assert {name: seen.get(name) for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "MAGPIE_URL")} == {
        "ANTHROPIC_BASE_URL": BOUND, "ANTHROPIC_AUTH_TOKEN": "magpie", "MAGPIE_URL": None}
    assert seen["ANTHROPIC_DEFAULT_OPUS_MODEL"] == "group/work"
    assert not [name for name in PROVIDER if seen.get(name) == "beside"]


def test_a_bound_model_reaches_codex_with_its_address(bound):
    argv, seen = bound("codex")
    given = tomllib.loads("\n".join(argv[index + 1] for index, word in enumerate(argv) if word == "-c"))
    own = tomllib.loads((Path(seen["CODEX_HOME"]) / "config.toml").read_text(encoding="utf-8"))

    for settings in (given, own):
        assert (settings["model"], settings["model_provider"]) == ("group/work", "magpie")
        assert settings["model_providers"]["magpie"]["base_url"] == f"{BOUND}/v1"
    assert not [name for name in (*PROVIDER, "MAGPIE_URL") if name in seen]


def test_a_bound_model_reaches_pi_with_its_address(bound):
    argv, seen = bound("pi")
    models = json.loads((Path(seen["PI_CODING_AGENT_DIR"]) / "models.json").read_bytes())["providers"]

    assert [argv[argv.index(option) + 1] for option in ("--provider", "--model")] == ["magpie", "group/work"]
    assert models["magpie"]["baseUrl"] == BOUND
    assert [model["baseUrl"] for model in models["magpie"]["models"]] == [BOUND]
    assert not [name for name in (*PROVIDER, "MAGPIE_URL") if name in seen]


def test_the_command_stays_as_it_is_where_there_is_no_env_program(desk, monkeypatch):
    monkeypatch.setattr(environment_module, "PureWindowsPath", PurePosixPath, raising=False)

    assert desk(["claude", "--flag"], {"OPENAI_API_KEY": STORED})["argv"] == ["claude", "--flag"]


def test_the_list_of_names_is_the_generated_one():
    from scripts.build import generate_harness_credentials as generator

    assert hasattr(generator, "TERMINAL_OUTPUT")
    names = json.loads(generator.TERMINAL_OUTPUT.read_bytes())
    assert names == generator.terminal_names(json.loads(generator.OUTPUT.read_bytes()))
    assert set(PROVIDER) <= set(names)
    assert not set(OTHER).intersection(names)


def test_one_place_starts_all_agent_terminals():
    calls = [path.relative_to(ROOT).as_posix() for path in (ROOT / "src").rglob("*.py")
             for _ in re.finditer(r"\.terminal_run\(", path.read_text(encoding="utf-8"))]

    assert calls == ["src/mobe/core/app/terminals/supervisor/supervisor.py"]
