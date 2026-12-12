"""Isolated fixtures with a stubbed daemon request port for daemon proxy CLI tests."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
import mobe.cli.runtime.entry  # noqa: F401

WORKER_ENV = ("MOBE_WORKER_ACTOR", "MOBE_WORKER_SESSION_REF", "MOBE_MANAGED_WORKER")
SYNTHETIC_ENDPOINT = "http://proxy.example.test:8080"
SYNTHETIC_CREDENTIAL_ENDPOINT = "http://user-token:pass-token@proxy.example.test:8080"


def proxy_state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "revision": 0,
        "mode": "auto",
        "source": "direct",
        "noProxy": [],
    }
    state.update(overrides)
    return state


class FakeDaemon:
    """Stubbed daemon request port recording every method call and parameters."""

    def __init__(self, answers: Mapping[str, Any] | None = None) -> None:
        self.answers: dict[str, Any] = dict(answers or {})
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(
        self, method: str, params: dict[str, Any] | None = None, **_kwargs: Any
    ) -> Any:
        payload = dict(params or {})
        self.calls.append((method, payload))
        answer = self.answers.get(method)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer(payload)
        return answer


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    for name in WORKER_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "mobe"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(_cli_get_services(), "require_initialized_mobe_home", lambda: None)
    monkeypatch.setattr(_cli_get_services(), "_stdin_isatty", lambda: False)


@pytest.fixture
def daemon(monkeypatch: pytest.MonkeyPatch) -> FakeDaemon:
    fake = FakeDaemon()
    monkeypatch.setattr(_cli_support, "_daemon_request", fake)
    return fake


@pytest.fixture
def tty(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    def set_tty(value: bool) -> None:
        monkeypatch.setattr(_cli_get_services(), "_stdin_isatty", lambda: value)

    return set_tty


def invoke(arguments: list[str], *, stdin: str | bytes | None = None) -> Any:
    return CliRunner().invoke(_cli_root_app, arguments, input=stdin)
