"""``mobe provider login`` for a key provider: the key never reaches argv.

A terminal gets a hidden prompt; a pipe needs ``--stdin`` and holds exactly one
line of at most 16384 bytes.  The key is never echoed and the IPC params are
exactly ``provider``, ``kind`` and ``secret``.
"""

from __future__ import annotations

import json

import pytest

from mobe.kernel import ipc_errors

from .conftest import SENTINEL, FakeDaemon, invoke

LOGIN = ["provider", "login", "openai", "--stdin"]
SENT = ("user.provider.login", {"provider": "openai", "kind": "api-key", "secret": SENTINEL})


def _login_answer(daemon: FakeDaemon) -> None:
    daemon.answers["user.provider.login"] = {"state": "ready", "provider": "openai"}


class HiddenPrompt:
    """Stand-in for ``getpass``: records each prompt and returns ``answer``."""

    def __init__(self) -> None:
        self.answer = SENTINEL
        self.prompts: list[str] = []

    def __call__(self, prompt: str, stream: object = None) -> str:
        self.prompts.append(prompt)
        return self.answer


@pytest.fixture
def hidden(monkeypatch: pytest.MonkeyPatch) -> HiddenPrompt:
    from mobe.cli.commands.provider import commands as provider_commands

    fake = HiddenPrompt()
    monkeypatch.setattr(provider_commands, "getpass", fake)
    return fake


def test_login_sends_exact_params_and_never_echoes_the_secret(daemon: FakeDaemon) -> None:
    _login_answer(daemon)

    result = invoke([*LOGIN, "--json"], stdin=SENTINEL + "\n")

    assert result.exit_code == 0, result.output
    assert daemon.calls == [SENT]
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["state"] == "ready"
    assert SENTINEL not in result.output


def test_login_renders_provider_and_state(daemon: FakeDaemon) -> None:
    _login_answer(daemon)

    result = invoke(LOGIN, stdin=SENTINEL)

    assert result.exit_code == 0, result.output
    assert daemon.calls == [SENT]
    assert "openai ready" in result.stdout
    assert SENTINEL not in result.output


def test_login_has_no_option_that_takes_the_key(daemon: FakeDaemon) -> None:
    for flag in ("--key", "--api-key", "--secret", "--api-key-stdin"):
        result = invoke(["provider", "login", "openai", flag, SENTINEL], stdin=SENTINEL)
        assert result.exit_code != 0
    assert daemon.calls == []


def test_a_pipe_without_stdin_flag_is_refused(daemon: FakeDaemon) -> None:
    result = invoke(["provider", "login", "openai", "--json"], stdin=SENTINEL)

    assert result.exit_code == 1
    assert daemon.calls == []
    assert json.loads(result.stdout)["code"] == ipc_errors.INVALID_ARGUMENT
    assert SENTINEL not in result.output


def test_a_terminal_gets_a_hidden_prompt(daemon: FakeDaemon, tty, hidden) -> None:  # type: ignore[no-untyped-def]
    tty(True)
    _login_answer(daemon)

    result = invoke(["provider", "login", "openai", "--json"])

    assert result.exit_code == 0, result.output
    assert len(hidden.prompts) == 1 and "openai" in hidden.prompts[0]
    assert daemon.calls == [SENT]
    assert SENTINEL not in result.output


@pytest.mark.parametrize("answer", ["", "k" * 16385, "a\rb"], ids=["empty", "over-cap", "carriage-return"])
def test_a_hidden_answer_is_checked_like_stdin(daemon: FakeDaemon, tty, hidden, answer) -> None:  # type: ignore[no-untyped-def]
    tty(True)
    hidden.answer = answer

    result = invoke(["provider", "login", "openai", "--json"])

    assert result.exit_code == 1
    assert daemon.calls == []
    assert json.loads(result.stdout)["code"] == ipc_errors.INVALID_ARGUMENT


def test_stdin_flag_refuses_a_terminal(daemon: FakeDaemon, tty, hidden) -> None:  # type: ignore[no-untyped-def]
    tty(True)

    result = invoke([*LOGIN, "--json"], stdin=SENTINEL)

    assert result.exit_code == 1
    assert daemon.calls == []
    assert hidden.prompts == []
    assert json.loads(result.stdout)["ok"] is False


@pytest.mark.parametrize("raw", [
    "", "\n", "fst9q\nsnd9q", "fst9q\nsnd9q\n", "cr9q\rrt9q", "zq9x\r\n", "\n\n",
])
def test_login_refuses_empty_or_multi_line_stdin(daemon: FakeDaemon, raw: str) -> None:
    result = invoke([*LOGIN, "--json"], stdin=raw)

    assert result.exit_code == 1
    assert daemon.calls == []
    error = json.loads(result.stdout)
    assert error["code"] == ipc_errors.INVALID_ARGUMENT
    if raw.strip():
        assert raw.strip().splitlines()[0] not in error["error"]


def test_login_accepts_exactly_the_byte_cap(daemon: FakeDaemon) -> None:
    _login_answer(daemon)
    secret = "k" * 16384

    result = invoke([*LOGIN, "--json"], stdin=secret + "\n")

    assert result.exit_code == 0, result.output
    assert daemon.calls[0][1]["secret"] == secret


@pytest.mark.parametrize(
    "raw", ["k" * 16385, "k" * 16385 + "\n", "k" * 40000], ids=["cap-plus-one", "cap-plus-one-newline", "far-over"]
)
def test_login_refuses_secrets_over_the_byte_cap(daemon: FakeDaemon, raw: str) -> None:
    result = invoke([*LOGIN, "--json"], stdin=raw)

    assert result.exit_code == 1
    assert daemon.calls == []
    assert json.loads(result.stdout)["code"] == ipc_errors.INVALID_ARGUMENT


def test_login_counts_the_cap_in_utf8_bytes(daemon: FakeDaemon) -> None:
    result = invoke([*LOGIN, "--json"], stdin="é" * 8193)

    assert result.exit_code == 1
    assert daemon.calls == []


def test_login_refuses_invalid_utf8(daemon: FakeDaemon) -> None:
    result = invoke([*LOGIN, "--json"], stdin=b"\xff\xfe-key")

    assert result.exit_code == 1
    assert daemon.calls == []
    assert json.loads(result.stdout)["code"] == ipc_errors.INVALID_ARGUMENT


def test_daemon_refusal_is_ok_false_and_exit_one(daemon: FakeDaemon) -> None:
    from mobe.cli.commands.common.services import get_services

    daemon.answers["user.provider.login"] = get_services().CliError(
        ipc_errors.TARGET_NOT_FOUND, "No matching gateway preset or configured account service.")

    result = invoke([*LOGIN, "--json"], stdin=SENTINEL)

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == ipc_errors.TARGET_NOT_FOUND
    assert SENTINEL not in result.output


@pytest.mark.parametrize("family", [["user", "provider"], ["user", "provider", "login"]])
def test_the_user_provider_family_is_gone(daemon: FakeDaemon, family: list[str]) -> None:
    result = invoke([*family, "openai", "--api-key-stdin"], stdin=SENTINEL)

    assert result.exit_code != 0
    assert daemon.calls == []
