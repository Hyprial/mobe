"""Which model provider a terminal program can use is one rule, and the daemon holds it.

The command line used to answer first with ``INVALID_ARGUMENT``: it named providers that no terminal program can use as
the way out, and it refused ``claude``, a name the daemon accepts for Claude's own sign-in.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app
from mobe.cli.commands.common.services import get_services
from mobe.core.runtime.ports.interface import TerminalProviderUnsupported, require_usable_model_choice
from mobe.kernel import HarnessLaunchSpec


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def daemon(method: str, params: dict[str, Any], **_: Any) -> dict[str, Any]:
        seen.append(params)
        try:
            require_usable_model_choice(HarnessLaunchSpec(
                params["harness"], params["name"], False, model=params.get("model"),
                model_provider=params.get("provider")))
        except TerminalProviderUnsupported as refused:
            raise get_services().CliError(refused.code, str(refused)) from refused
        return {"ok": True, "launchId": "launch"}

    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", lambda: None)
    monkeypatch.setattr(support, "worker_session_binding", lambda: None)
    monkeypatch.setattr(support, "_daemon_request", daemon)
    return seen


def _start(harness: str, provider: str) -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(
        app, ["agent", "start", harness, "--name", "worker", "--provider", provider, "--json"])
    return result.exit_code, json.loads(result.stdout)


@pytest.mark.parametrize("provider", ["anthropic", "claude"])
def test_claudes_own_names_reach_the_daemon(calls: list, provider: str) -> None:
    code, answer = _start("claude", provider)

    assert code == 0, answer
    assert [params["provider"] for params in calls] == [provider]


@pytest.mark.parametrize(("harness", "provider", "way_out"), [
    ("claude", "vendor", "--provider anthropic --model sonnet"),
    ("claude", "deepseek", "--provider anthropic --model sonnet"),
    ("agy", "vendor", "agy in a terminal uses only its own sign-in"),
    ("agy", "google", "agy in a terminal uses only its own sign-in"),
])
def test_a_provider_no_terminal_can_use_gets_the_answer_of_the_daemon(
    calls: list, harness: str, provider: str, way_out: str,
) -> None:
    code, answer = _start(harness, provider)

    assert code == 1 and len(calls) == 1
    assert answer["code"] == "INTERACTIVE_PROVIDER_UNSUPPORTED"
    assert way_out in answer["error"] and "supports model provider" not in answer["error"]


@pytest.mark.parametrize(("harness", "provider"), [("claude", " "), ("agy", " "), ("codex", "vendor")])
def test_other_mistakes_are_still_found_before_a_request(calls: list, harness: str, provider: str) -> None:
    code, answer = _start(harness, provider)

    assert code == 1 and answer["code"] == "INVALID_ARGUMENT" and not calls
