"""A sleeping Agent and a restart ask about the settings as a start by hand does, and launch nothing they refuse.

The Agent's provider or keys can change while its stored row keeps what it was started with. The row alone then looks
usable, and Claude would run without a word on the Claude account this Agent was signed in to. Every refusal is
asserted by the launches that did not happen; the controls show that the same path does launch.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

import pytest

from mobe.core.app.terminals import members
from mobe.core.app.terminals.members import restore_member
from mobe.core.domain.pac.contracts.restore import PacRestoreFacts
from mobe.kernel import HarnessLaunchSpec, ipc_errors
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.daemon.harnesses.missing_program.test_refused_start_owners import HOUR_MS, _keyed, _which_without
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app, lifecycle_host as lifecycle_host, managed_lifecycle as managed_lifecycle, pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_message_start import _journal_rows, _listed
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)

KEY = ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
PROVIDER = ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED
OWN = {"model_provider": "anthropic", "model": "sonnet"}


def _saved(app: Any, **choice: Any) -> None:
    app.agents.save(replace(app.agents.require("worker"), **choice))


def _change(app: Any, monkeypatch: pytest.MonkeyPatch, setting: str) -> None:
    if setting == "key":
        _keyed(app, monkeypatch)
    elif setting == "provider":
        _saved(app, provider="deepseek", model=None)
    else:
        _saved(app, harness_args={"claude": ("--provider", "deepseek")})


def _last_error(app: Any) -> str:
    with app._lifecycle_manager._store._state_db.read() as db:
        return db.execute("SELECT error FROM lifecycle_operations ORDER BY rowid DESC LIMIT 1").fetchone()[0]


@pytest.fixture
def asleep(app: Any, lifecycle_host: Any, pinned_binary: Any, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    launched: list[HarnessLaunchSpec] = []
    lifecycle_host(lambda spec: launched.append(spec) or _Process())

    def sleep(member: str = "worker") -> tuple[HarnessLaunchSpec, list[HarnessLaunchSpec]]:
        app.agents.create("worker", provider="anthropic", model="sonnet", preferred_harness="claude")
        assert app.agents.record_activity("worker") is True
        app.desired_state.upsert_harness(HarnessLaunchSpec("claude", "worker", False, member=member, **OWN))
        app._pac_graph_authority = type("Pac", (), {
            "restore_facts": lambda self, _: PacRestoreFacts(), "close": lambda self, *_: True})()
        later = int(time.time() * 1000) + 17 * HOUR_MS
        app._restore_now_ms = lambda: later
        with monkeypatch.context() as patch:
            patch.setattr(members, "restore_member", lambda *_: True)
            app._restore_harnesses()
        assert app.agents.projection("worker").restore_disposition is not None and not launched
        row, = app.desired_state.load().harnesses
        return row, launched

    return sleep


def _wake(app: Any, *, new_message: bool = True) -> bool:
    return app._wake_dormant_agent("worker", reason="pending-work", new_message=new_message)


def test_a_wake_with_unchanged_settings_launches(app: Any, asleep: Any) -> None:
    _, launched = asleep()

    assert _wake(app)

    assert [(spec.model_provider, spec.model) for spec in launched] == [("anthropic", "sonnet")]


@pytest.mark.parametrize("program", ["there", "missing"])
@pytest.mark.parametrize(("setting", "code", "way_out"), [
    ("provider", PROVIDER, "--provider anthropic --model sonnet"),
    ("arguments", PROVIDER, "--provider anthropic --model sonnet"),
    ("key", KEY, "mobe agent secret revoke worker g1"),
])
def test_a_wake_launches_nothing_after_the_settings_changed(
    app: Any, asleep: Any, monkeypatch: pytest.MonkeyPatch, setting: str, code: str, way_out: str, program: str,
) -> None:
    row, launched = asleep()
    _change(app, monkeypatch, setting)
    if program == "missing":
        _which_without(monkeypatch, "claude")

    assert not _wake(app)

    assert not launched
    assert way_out in _last_error(app)
    shown = _listed(app)["startupFailure"]
    assert shown["code"] == code and "'mobe agent start claude --name worker'" in shown["message"]
    assert app.desired_state.load().harnesses == (row,)
    assert app.agents.projection("worker").restore_disposition is not None


def test_only_a_new_message_wakes_it_once_the_provider_is_put_right(app: Any, asleep: Any) -> None:
    _, launched = asleep()
    _saved(app, provider="deepseek", model=None)
    assert not _wake(app)
    rows = _journal_rows(app)
    assert not _wake(app) and not _wake(app, new_message=False)
    assert _journal_rows(app) == rows

    _saved(app, provider="anthropic", model="sonnet")

    assert not _wake(app, new_message=False) and not launched
    assert _wake(app) and len(launched) == 1


def test_a_named_member_is_woken_with_its_own_provider(app: Any, asleep: Any) -> None:
    _, launched = asleep("second")
    _saved(app, provider="deepseek", model=None)

    assert _wake(app)

    assert [(spec.member, spec.model_provider) for spec in launched] == [("second", "anthropic")]


def test_a_provider_saved_for_another_program_does_not_keep_claude_asleep(app: Any, asleep: Any) -> None:
    _, launched = asleep()
    _saved(app, provider="deepseek", model=None, preferred_harness="pi")

    assert _wake(app) and len(launched) == 1


@pytest.mark.parametrize(("setting", "code"), [(None, None), ("provider", PROVIDER), ("key", KEY)])
def test_a_restart_looks_past_the_provider_in_the_row(
    app: Any, interactive_member: Any, monkeypatch: pytest.MonkeyPatch, setting: str | None, code: str | None,
) -> None:
    supervisor, stored, _ = interactive_member
    row = replace(stored, **OWN)
    app.desired_state.upsert_harness(row)
    _saved(app, provider="anthropic", model="sonnet", preferred_harness="claude")
    if setting is not None:
        _change(app, monkeypatch, setting)
    supervisor.rows = ()
    monkeypatch.setattr(app._harnesses, "status", lambda: ())

    assert restore_member(app, app.desired_state.load(), row) is (setting is None)

    after, = app.desired_state.load().harnesses
    assert after == (row if setting is None else replace(row, status="failed"))
    assert len(supervisor.launches) == 1
    if code is not None:
        assert _listed(app)["startupFailure"]["code"] == code
