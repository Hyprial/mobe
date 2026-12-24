"""Claude in a terminal never drops the chosen provider without a word.

A start with a provider Claude cannot use took the user's own Claude quota.
The refusal comes before anything is written; a start from a message or a
restore meets the same one in the adapter.  ``INTERACTIVE_PROVIDER_UNSUPPORTED``
is not declared for ``agent.start`` on this branch yet, so the code is asserted
where it is raised and only the text at the request.
"""

from __future__ import annotations

import pytest

from mobe.core.app.application.actors.agent_start.preflight import check_provider
from mobe.core.runtime.ports.interface import (
    AgentProviderCredentialMissing, HarnessModelProviderError, TerminalProviderUnsupported,
)
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.harnesses.interactive.claude_connector.test_launch import prepare
from tests.daemon.lifecycle.test_unified_agent_start import app as app, start

WAY_OUT = "Choose a Magpie model for this Agent, then start it again without --provider and --model."
BINDING = {"bindingId": "binding-1", "revision": 1}
REFUSED = [
    {"model_provider": "deepseek", "model": None},
    {"model_provider": "deepseek", "model": "sonnet"},
    {"model_provider": None, "model": "deepseek-flash"},
    {"model_provider": None, "model": None, "args": ("--model", "deepseek-flash")},
    {"model_provider": "vendor", "model": None},
]
CLAUDE_ITSELF = [
    {"model_provider": None, "model": None},
    {"model_provider": None, "model": "sonnet"},
    {"model_provider": "anthropic", "model": "sonnet"},
    {"model_provider": "claude", "model": None},
]


@pytest.mark.parametrize("choice", REFUSED)
def test_the_adapter_refuses_before_it_writes_a_file(tmp_path, choice) -> None:
    with pytest.raises(TerminalProviderUnsupported) as refused:
        prepare(tmp_path, spec_changes=choice)

    assert refused.value.code == "INTERACTIVE_PROVIDER_UNSUPPORTED" and refused.value.permanent_start_failure
    assert WAY_OUT in str(refused.value)
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("choice", [*CLAUDE_ITSELF, {"model": "deepseek-flash", "model_binding": BINDING}])
def test_claude_itself_and_a_magpie_model_still_start(tmp_path, choice) -> None:
    launch = prepare(tmp_path, spec_changes=choice)

    model = choice["model"]
    assert ("--model" in launch.argv) is (model is not None)
    assert model is None or launch.argv[launch.argv.index("--model") + 1] == model


@pytest.mark.parametrize("options", [
    {"provider": "deepseek"}, {"model": "deepseek-flash"}, {"args": ["--model", "deepseek-flash"]},
])
def test_a_refused_start_leaves_no_agent_and_no_launch_row(app, monkeypatch, options) -> None:
    launched = []
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args, **kwargs: launched.append(args))

    with pytest.raises(DaemonRequestError, match="Choose a Magpie model"):
        start(app, harness="claude", mode="interactive", **options)

    assert launched == [] and app.agents.get("worker") is None
    assert app.desired_state.load().harnesses == ()


def test_saved_arguments_are_refused_before_a_launch_row(app, tmp_path) -> None:
    app.agents.create("worker", harness_args={"claude": ("--model", "deepseek-flash")})
    launch = {"provider": "claude", "name": "worker", "headless": False, "cwd": str(tmp_path)}

    with pytest.raises(DaemonRequestError) as refused:
        app._ipc_lifecycle_start("lifecycle.start", launch)

    assert refused.value.code == "INTERACTIVE_PROVIDER_UNSUPPORTED" and WAY_OUT in str(refused.value)
    assert app.desired_state.load().harnesses == ()


@pytest.mark.parametrize(("kind", "code"), [
    (HarnessModelProviderError, "INVALID_ARGUMENT"),
    (AgentProviderCredentialMissing, "INTERACTIVE_KEY_CONNECTION_UNSUPPORTED"),
    (TerminalProviderUnsupported, "INTERACTIVE_PROVIDER_UNSUPPORTED"),
])
def test_a_start_without_a_request_handler_keeps_code_and_text(kind, code) -> None:
    error = kind("what to do next")

    assert isinstance(error, DaemonRequestError) and isinstance(error, ValueError)
    assert (error.code, str(error), error.data) == (code, "what to do next", None)


def test_the_provider_saved_with_a_claude_agent_counts(app) -> None:
    saved = app.agents.create("worker", provider="deepseek", preferred_harness="claude")
    plain = HarnessLaunchSpec("claude", "worker", False)

    with pytest.raises(DaemonRequestError) as refused:
        check_provider(plain, saved)

    assert refused.value.code == "INTERACTIVE_PROVIDER_UNSUPPORTED"
    check_provider(HarnessLaunchSpec("claude", "worker", False, model_binding=BINDING), saved)
    check_provider(HarnessLaunchSpec("claude", "worker", False, model_provider="anthropic"), saved)


def test_a_provider_saved_for_another_program_does_not_stop_claude(app) -> None:
    saved = app.agents.create("worker", provider="deepseek", preferred_harness="pi")

    check_provider(HarnessLaunchSpec("claude", "worker", False), saved)
    check_provider(HarnessLaunchSpec("pi", "worker", False, model_provider="deepseek"), saved)
