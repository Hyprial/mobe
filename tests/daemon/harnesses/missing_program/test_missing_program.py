"""Every path that starts a harness program refuses a missing one with the same code and text."""

from types import SimpleNamespace

import pytest

from mobe.core.app.lifecycle import program_check
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors

HARNESSES = ["claude", "codex", "pi", "agy"]


@pytest.fixture
def path_without(monkeypatch):
    def arrange(*gone):
        monkeypatch.delenv("MOBE_CLAUDE_EXECUTABLE", raising=False)
        monkeypatch.setattr(program_check.shutil, "which", lambda name: None if name in gone else f"/bin/{name}")

    return arrange


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_text_names_the_program_its_page_and_both_next_steps(path_without, harness):
    path_without(harness)
    text = program_check.missing_program(harness, None)
    assert text.startswith(f"{harness} was not found. Install it first: https://")
    assert "start the Agent again yourself" in text and "restart the daemon" in text


@pytest.mark.parametrize("harness", HARNESSES)
def test_a_stored_program_that_is_gone_reads_the_same_and_shows_no_path(path_without, harness):
    stored = (f"/private/bin/{harness}",)
    path_without("/private/bin/tool")
    assert program_check.missing_program(harness, stored) is None
    path_without(harness, stored[0])
    text = program_check.missing_program(harness, stored)
    assert text is not None and "/private" not in text


def test_a_configured_claude_program_is_the_one_checked(path_without, monkeypatch):
    path_without("claude")
    monkeypatch.setenv("MOBE_CLAUDE_EXECUTABLE", "/opt/claude")
    assert program_check.missing_program("claude", None) is None


@pytest.mark.parametrize("harness", HARNESSES)
def test_a_member_started_through_the_harness_port_is_refused(path_without, harness):
    from mobe.core.app.composition.harness_ports import HarnessPortClient

    path_without(harness)
    client = object.__new__(HarnessPortClient)
    client.call = lambda *args, **kwargs: pytest.fail("the harness runtime was asked to start")
    with pytest.raises(DaemonRequestError) as refused:
        client.start(HarnessLaunchSpec(harness, "w", True, member="review"))
    assert refused.value.code == ipc_errors.HARNESS_BINARY_MISSING


@pytest.mark.parametrize("harness", HARNESSES)
def test_a_lifecycle_ensure_is_rejected_before_the_harness_runtime(path_without, harness):
    from mobe.core.app.lifecycle.atomic_lifecycle_ports import HarnessLifecycleDomainPort
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand

    path_without(harness)
    published = []
    port = object.__new__(HarnessLifecycleDomainPort)
    port.domain = "harness"
    port._generation = port._version = lambda: 1
    port._router = SimpleNamespace(publish=lambda event, **_: published.append(event))
    port._submit_domain = lambda request: pytest.fail("the harness runtime was asked to start")
    payload = object.__new__(EnsureHarnessCommand)
    object.__setattr__(payload, "spec", SimpleNamespace(harness=harness, command=None))
    port._perform(SimpleNamespace(payload=payload, correlation_id="c", attempt_token="a"))
    assert [event.code for event in published] == [ipc_errors.HARNESS_BINARY_MISSING]


def test_a_running_member_is_not_refused_for_a_path_that_is_gone(path_without):
    from mobe.core.app.composition.harness_ports import HarnessPortClient

    path_without("claude")
    program_check.require_program("claude", None, lambda: True)
    client = object.__new__(HarnessPortClient)
    client.member_may_run = lambda spec: True
    asked = []
    client.call = lambda *args, **kwargs: asked.append(args) or SimpleNamespace(changed=False)
    assert client.start(HarnessLaunchSpec("claude", "w", False, member="review")) is False
    assert len(asked) == 1
