"""Every command that a refused terminal start shows is one the command line accepts.

The texts are produced by the daemon and the command line parser is never asked, so
a wrong option order stays unseen until a user types it.  Here the real parser reads
each command; nothing is run.  The guides and the operator skill are read the same way,
except for synopses and for a bare ``mobe agent start pi`` that only names the command.  ``agent start`` passes unknown options on to the
program, so a command is accepted only when nothing is left over.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
from typer.main import get_command

from mobe.cli.commands.agent.provider.commands import seed_new_agent
from mobe.cli.runtime import entry
from mobe.core.app.application.actors.agent_start import preflight
from mobe.core.app.composition.cells.own_member.effects import switch_step
from mobe.core.runtime.ports.interface import (
    AgentProviderCredentialMissing, TerminalProviderUnsupported, pi_provider_environment,
    require_usable_model_choice, validate_model_selection,
)
from mobe.kernel import HarnessLaunchSpec

COMMAND = re.compile(r"mobe agent [^'(),.;\n]+")
SHOWN = {
    "agent args clear", "agent create", "agent model configure", "agent provider login",
    "agent secret remove", "agent secret revoke", "agent start", "agent tui attach",
}


def _parse(command: str) -> str:
    """Return the path of the accepted command; ``--help`` ends the parsing early."""

    current, words, context, name, path = get_command(entry.app), shlex.split(command)[1:], None, "mobe", []
    try:
        while True:
            context = current.make_context(name, words, parent=context)
            if not hasattr(current, "resolve_command"):
                break
            rest = [*getattr(context, "_protected_args", ()), *context.args]
            name, current, words = current.resolve_command(context, rest)
            path.append(name)
    except typer.Exit:
        return " ".join(path)
    assert context.args == [], f"{command!r} leaves {context.args}"
    return " ".join(path)


def _refusal(**options) -> str:
    with pytest.raises(TerminalProviderUnsupported) as refused:
        require_usable_model_choice(HarnessLaunchSpec(name="worker", headless=False, **options))
    return str(refused.value)


def _secrets(monkeypatch, *, grant="model", service="vendor", harness="pi") -> str:
    grants = [SimpleNamespace(grant_id=name, logical_launch_purpose=lambda kind=kind: kind)
              for name, kind in ((grant, "model"), ("forge", "service"))]
    monkeypatch.setattr(preflight, "_stored_keys", lambda *_: (service,))
    daemon = SimpleNamespace(_agent_registry=SimpleNamespace(secret_inventory=lambda _: grants))
    return preflight._secret_refusal(
        daemon, SimpleNamespace(actor="worker"), HarnessLaunchSpec(harness, "worker", False), logical=False)


def _texts(monkeypatch, tmp_path) -> list[str]:
    with pytest.raises(AgentProviderCredentialMissing) as pi:
        pi_provider_environment(HarnessLaunchSpec("pi", "worker", False, model_provider="deepseek"), {},
                                native_root=tmp_path, allow_legacy_home_fallback=False)
    hints = [seed_new_agent(None, "worker", default, json_output=True, preferred_harness=program,
                            model_provider=vendor)["hint"]
             for default, program, vendor in ((None, None, None), ("claude", "pi", None), ("codex", "codex", "vendor"))]
    return [
        _refusal(harness="claude", model_provider="deepseek", member="harness"),
        _refusal(harness="claude", args=("--model", "deepseek-flash")),
        _refusal(harness="agy", args=("--provider", "google")),
        _secrets(monkeypatch), _secrets(monkeypatch, harness="agy"), str(pi.value), *(line for hint in hints for line in hint),
        preflight.running_in_terminal("worker"), preflight.running_in_terminal("worker", "harness"),
        switch_step("codex", "worker"),
        preflight._secret_refusal(None, None, HarnessLaunchSpec("claude", "worker", False), logical=False),
    ]


def test_the_command_line_accepts_every_command_of_a_refusal(monkeypatch, tmp_path) -> None:
    commands = {found.strip() for text in _texts(monkeypatch, tmp_path) for found in COMMAND.findall(text)}
    accepted, wrong = set(), {}
    for command in sorted(commands):
        try:
            accepted.add(_parse(command))
        except (entry.TyperClickException, AssertionError) as error:
            wrong[command] = getattr(error, "message", str(error))

    assert wrong == {}
    assert accepted == SHOWN
    validate_model_selection("claude", "anthropic", "sonnet")


@pytest.mark.parametrize("page", [
    "src/mobe/skills/mobe-ops/SKILL.md", "docs/guides/cell-authority-migration.md", "docs/guides/authority-supervisor.md",
])
def test_the_command_line_accepts_every_start_a_page_shows(page) -> None:
    text = (Path(__file__).parents[5] / page).read_text(encoding="utf-8")
    shown = [command.partition(" -- ")[0] for command in re.findall(r"`(mobe agent (?:start|tui attach) [^`]+)`", text)
             if re.search("<| --", command) and "[" not in command and "..." not in command]
    assert shown
    for command in shown:
        assert _parse(re.sub(r"<[^>]+>|\|[\w|]+", lambda part: "worker" * (part[0][0] == "<"), command)) in {"agent start", "agent tui attach"}


@pytest.mark.parametrize("command", [
    "mobe agent create worker", "mobe agent start worker --harness claude", "mobe agent start claude --name worker --harness x",
])
def test_the_check_notices_a_wrong_command(command) -> None:
    with pytest.raises((entry.TyperClickException, AssertionError)):
        _parse(command)


def test_agy_with_keys_is_told_only_what_agy_can_do(monkeypatch) -> None:
    text = _secrets(monkeypatch, harness="agy")

    assert "Magpie" not in text
    steps = ["secret revoke worker forge", "secret revoke worker model", "secret remove --agent worker --service vendor",
             "provider login agy --actor worker", "start it again"]
    assert [step for step in steps if step not in text] == []
    assert sorted(steps, key=text.index) == steps


def test_names_with_a_space_stay_one_word(monkeypatch) -> None:
    text = _secrets(monkeypatch, grant="old key", service="my vendor")

    assert "secret revoke worker 'old key'" in text and "--service 'my vendor'" in text
    assert "attach 'my worker' --member harness" in preflight.running_in_terminal("my worker", "harness")
