"""A program in a terminal never drops the chosen provider without a word.

A start with a provider Claude cannot use took the user's own Claude quota.
The refusal comes before anything is written; a start from a message or a
restore meets the same one in the adapter.  ``INTERACTIVE_PROVIDER_UNSUPPORTED``
is not declared for ``agent.start`` on this branch yet, so the code is asserted
where it is raised.  The request layer hides the text of an undeclared code, so
``_refusal`` reads the error it was raised from.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.app.application.actors.agent_start.preflight import check_model_choice
from mobe.core.app.composition.cells.agents import attach_agent_cells
from mobe.core.runtime.ports.interface import (
    AgentProviderCredentialMissing, HarnessModelProviderError, TerminalProviderUnsupported,
    require_usable_model_choice,
)
from mobe.identity import SecretSource
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.daemon.harnesses.interactive.claude_connector.test_launch import prepare
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    lifecycle_host as lifecycle_host, managed_lifecycle as managed_lifecycle, pinned_binary as pinned_binary,
)
from tests.daemon.lifecycle.test_unified_agent_start import app as app, start

WAY_OUT = "Choose a Magpie model for this Agent, then start it again without --provider and --model."
SIGN_IN = "mobe agent start claude --name worker --provider anthropic --model sonnet"
BINDING = {"bindingRef": "1" * 32, "bindingRevision": 1}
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

    assert WAY_OUT in _refusal(app, harness="claude", **options)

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


def _refusal(app, **options) -> str:
    with pytest.raises(DaemonRequestError) as refused:
        start(app, mode="interactive", **options)
    raised = refused.value if refused.value.code != "DAEMON_ERROR" else refused.value.__context__
    assert isinstance(raised, TerminalProviderUnsupported)
    return str(raised)


def _saved_deepseek_refused(app) -> str:
    app.handle("agent.create", {"name": "worker", "preferredHarness": "claude", "provider": "deepseek"})
    text = _refusal(app, harness="claude")
    assert app.desired_state.load().harnesses == ()
    return text


def test_a_magpie_model_starts_an_agent_with_a_saved_deepseek(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch,
) -> None:
    launched = []
    lifecycle_host(lambda spec: launched.append(spec) or _Process())
    fs, _ = org_fs(f"user:{app.owner}")
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=fs))
    app._cell_runtime, _ = runtime(tmp_path, fs)
    app._agent_cell_registrar = attach_agent_cells(app, app._cell_runtime)
    app._agent_cells_detach = app._agent_cell_registrar.detach
    assert WAY_OUT in _saved_deepseek_refused(app)
    app.model_provider = SimpleNamespace(list_models=lambda: ("group/work",))
    status = app.handle("agent.model.status", {"name": "worker"}, _trusted_message_origin="ipc")

    app.handle("agent.model.configure", {
        "name": "worker", "operationId": "choose", "expectedBindingRevision": 0,
        "expectedCellRevision": status["cell"]["revision"],
        "configuration": {"harness": "claude", "model": "group/work", "mode": "interactive"},
    }, _trusted_message_origin="ipc")
    assert start(app, harness="claude", mode="interactive")["running"] is True

    (spec,) = launched
    assert (spec.model, spec.model_provider) == ("group/work", None) and spec.model_binding is not None


def test_the_named_command_goes_back_to_claudes_own_sign_in_for_good(app, pinned_binary, lifecycle_host) -> None:
    launched = []
    lifecycle_host(lambda spec: launched.append(spec) or _Process())
    text = _saved_deepseek_refused(app)
    assert SIGN_IN in text and "args clear" not in text
    assert SIGN_IN in _refusal(app, harness="claude", model="sonnet")

    assert start(app, harness="claude", mode="interactive", provider="anthropic", model="sonnet")["running"] is True

    assert [spec.model for spec in launched] == ["sonnet"]
    check_model_choice(HarnessLaunchSpec("claude", "worker", False), app.agents.get("worker"))


def test_saved_arguments_and_a_named_member_change_the_command() -> None:
    spec = HarnessLaunchSpec("claude", "worker", False, member="harness", args=("--model", "deepseek-flash"))

    with pytest.raises(TerminalProviderUnsupported) as refused:
        require_usable_model_choice(spec)

    assert "mobe agent args clear worker claude" in str(refused.value)
    assert "mobe agent start claude --name worker --member harness --provider" in str(refused.value)


@pytest.mark.parametrize(("harness", "options"), [
    ("claude", {"provider": "deepseek"}), ("agy", {"provider": "google"}), ("pi", {}),
])
def test_the_way_out_is_for_the_refused_member(app, pinned_binary, harness, options) -> None:
    app.handle("agent.create", {"name": "worker"})
    if harness == "pi":
        app._agent_registry.ensure_home("worker")
        app._agent_registry.grant_secret(
            "worker", grant_id="model", source=SecretSource.AGENT_PRIVATE, entry_id="deepseek",
            field_name="KEY", environment_names=("DEEPSEEK_API_KEY",), revision=1)

        def refused(**member):
            with pytest.raises(DaemonRequestError) as error:
                start(app, harness=harness, mode="interactive", **member)
            return str(error.value)
    else:
        def refused(**member):
            return _refusal(app, harness=harness, **options, **member)

    assert "--member" not in refused()
    named = refused(member="harness")
    assert "This start was for the member 'harness': add --member harness" in named
    assert harness != "claude" or "mobe agent start claude --name worker --member harness --provider" in named


def test_agy_is_refused_before_a_row_and_never_sent_to_magpie(app, monkeypatch) -> None:
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args, **kwargs: pytest.fail("launched"))

    text = _refusal(app, harness="agy", provider="google")

    assert "agy in a terminal uses only its own sign-in" in text and "Magpie" not in text and app.agents.get("worker") is None


def test_saved_agy_arguments_go_away_with_the_named_command(app, pinned_binary, monkeypatch) -> None:
    saved = {"agy": ["--provider", "google"]}
    app.handle("agent.create", {"name": "worker", "preferredHarness": "agy", "harnessArgs": saved})
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args, **kwargs: {})

    assert "mobe agent args clear worker agy" in _refusal(app, harness="agy")
    assert "args clear" not in _refusal(app, harness="agy", provider="google", ignoreStoredHarnessArgs=True)
    app.handle("agent.harness-args.clear", {"name": "worker", "harness": "agy", "expectedHarnessArgs": saved})

    assert app.agents.get("worker").args_for("agy") == ()
    assert start(app, harness="agy", mode="interactive")["ok"] is True


def test_the_provider_saved_with_a_claude_agent_counts(app) -> None:
    saved = app.agents.create("worker", provider="deepseek", preferred_harness="claude")
    plain = HarnessLaunchSpec("claude", "worker", False)

    with pytest.raises(DaemonRequestError) as refused:
        check_model_choice(plain, saved)

    assert refused.value.code == "INTERACTIVE_PROVIDER_UNSUPPORTED"
    check_model_choice(HarnessLaunchSpec("claude", "worker", False, model_binding=BINDING), saved)
    check_model_choice(HarnessLaunchSpec("claude", "worker", False, model_provider="anthropic"), saved)


def test_a_provider_saved_for_another_program_does_not_stop_claude(app) -> None:
    saved = app.agents.create("worker", provider="deepseek", preferred_harness="pi")

    check_model_choice(HarnessLaunchSpec("claude", "worker", False), saved)
    check_model_choice(HarnessLaunchSpec("pi", "worker", False, model_provider="deepseek"), saved)
