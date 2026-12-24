"""A DeepSeek start without a key names steps that lead to a start.

The old text asked for a key, and a terminal start with a key is refused too.
Each case follows the new text: the Magpie model is saved for real, and the
start is admitted only without the two options the text says to drop.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from mobe.core.app.application.model_binding.admission import pin
from mobe.core.app.application.model_binding.configure.service import gateway_binding
from mobe.core.edge.adapters.harness.codex.interface import prepare_codex_terminal
from mobe.core.runtime.ports.interface import (
    AgentProviderCredentialMissing, claude_provider_environment, codex_provider_configuration, pi_provider_environment,
)
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import rig as rig
from tests.daemon.application.actors.model_configuration.test_coordinator import setup as setup
from tests.daemon.application.actors.model_configuration.test_gateway import gateway as gateway

MAGPIE = "Choose a Magpie model for this Agent, then start it again without --provider and --model."


def _names_no_key_step(text: str) -> bool:
    return "DEEPSEEK_API_KEY" not in text and "secret grant" not in text


def test_a_codex_terminal_is_told_to_take_a_magpie_model(tmp_path) -> None:
    root = tmp_path.resolve()
    roots = SimpleNamespace(native_root=root / "native", tool_home=root / "home", workspace_root=root / "work")
    for directory in (roots.native_root, roots.tool_home, roots.workspace_root):
        directory.mkdir(mode=0o700)

    with pytest.raises(AgentProviderCredentialMissing) as refused:
        prepare_codex_terminal(
            HarnessLaunchSpec("codex", "worker", False, model_provider="deepseek"),
            context=SimpleNamespace(harness="codex", roots=roots), command=("/bin/codex",), cwd=roots.workspace_root,
            environment={"CODEX_HOME": str(roots.native_root), "HOME": str(roots.tool_home)},
            interactive_channel=dict(session_ref_file=root / "ref", actor="worker", mobe_home=root, state_dir=root),
        )

    text = str(refused.value)
    assert MAGPIE in text and _names_no_key_step(text) and "sign-in" not in text


@pytest.mark.parametrize("member", [None, "harness"])
def test_codex_without_a_key_names_the_refused_member(member) -> None:
    spec = HarnessLaunchSpec("codex", "worker", member=member, model_provider="deepseek")

    with pytest.raises(AgentProviderCredentialMissing) as refused:
        codex_provider_configuration(spec, {}, allow_legacy_home_fallback=False)

    assert MAGPIE in str(refused.value)
    assert ("add --member harness" in str(refused.value)) is (member is not None)


def test_claude_gets_the_same_text_as_codex() -> None:
    spec = HarnessLaunchSpec("claude", "worker", False, model_provider="deepseek")

    with pytest.raises(AgentProviderCredentialMissing) as refused:
        claude_provider_environment(spec, {}, allow_legacy_home_fallback=False)

    text = str(refused.value)
    assert MAGPIE in text and _names_no_key_step(text) and "sign-in" not in text


@pytest.mark.parametrize("harness", ["codex", "claude", "pi"])
def test_the_magpie_step_is_admitted_only_without_the_two_options(setup, gateway, harness) -> None:
    app, agent, *_ = setup
    runtime, _ = gateway_binding(app, {"name": agent.actor}, supports=lambda *_: True)
    runtime.configure_selection("saved", 0, 1, {"harness": harness, "model": "group/work"})

    for options in ({"model_provider": "deepseek"}, {"model": "deepseek-flash"}):
        with pytest.raises(DaemonRequestError) as refused:
            pin(app, HarnessLaunchSpec(harness, agent.actor, False, **options))
        assert refused.value.code == "MODEL_COMBINATION_UNSUPPORTED"
    admitted = pin(app, HarnessLaunchSpec(harness, agent.actor, False))

    assert (admitted.model, admitted.model_provider) == ("group/work", None)


def test_pi_may_also_use_its_own_sign_in(tmp_path) -> None:
    spec = HarnessLaunchSpec("pi", "worker", False, model_provider="deepseek")

    def environment() -> dict[str, str]:
        return pi_provider_environment(spec, {}, native_root=tmp_path, allow_legacy_home_fallback=False)

    with pytest.raises(AgentProviderCredentialMissing) as refused:
        environment()
    text = str(refused.value)
    assert MAGPIE in text and _names_no_key_step(text)
    assert "'mobe agent provider login pi --actor worker'" in text

    (tmp_path / "auth.json").write_text(json.dumps({"deepseek": {"type": "api_key", "key": "fixture-only"}}))

    assert environment() == {}
