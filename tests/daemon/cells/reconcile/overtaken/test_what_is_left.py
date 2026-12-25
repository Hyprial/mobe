"""When a member counts as gone after its removal (``composition/cells/member_rows``).

A member with no terminal is never asked about one; a home with no terminal host has none; a host that does not answer
may have one; and Codex's ``app-server`` terminal counts like the ``tui``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.composition.cells.member_rows.saved import whats_left
from mobe.core.app.composition.cells.reconcile import AppMemberEffectPort
from mobe.core.domain.cells.reconcile.effects import DictLocalMemberFacts
from mobe.core.runtime.ports import ObservedTerminal, TerminalEvidence


class _Host:
    def __init__(self, rows: Any = (), *, absent: bool = False) -> None:
        self.rows, self.absent, self.asked = rows, absent, []

    def member_roles_snapshot(self, keys: Any) -> Any:
        self.asked.append(tuple(key.role for key in keys))
        if self.rows is None:
            return None
        return tuple(ObservedTerminal(key, key.role, self.rows[key.role], None, "core", "launch", process_pid=1)
                     for key in keys if key.role in self.rows)

    def core_absent(self) -> bool:
        return self.absent


_HARNESSES = SimpleNamespace(
    actor=SimpleNamespace(start_timeout=0.0), await_starts_ended=lambda *_args, **_kwargs: ())
_INTENT = SimpleNamespace(agent_id="a.one", fence=SimpleNamespace(member="helper", cell_id="c"))


def _left(monkeypatch: pytest.MonkeyPatch, host: _Host, **kwargs: Any) -> str | None:
    from mobe.core.app.terminals import members

    monkeypatch.setattr(members, "member_supervisor", lambda _app: host)
    return whats_left(SimpleNamespace(), _INTENT, _HARNESSES, "foo", None, "helper", **kwargs)


def test_a_home_with_no_terminal_host_has_no_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _left(monkeypatch, _Host(None, absent=True)) is None


def test_a_host_that_does_not_answer_may_still_have_the_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _left(monkeypatch, _Host(None)) == "its terminal may still run"


def test_the_app_server_terminal_counts_like_the_tui(monkeypatch: pytest.MonkeyPatch) -> None:
    host = _Host({"tui": TerminalEvidence.PROGRAM_ENDED, "app-server": TerminalEvidence.LIVE})

    assert _left(monkeypatch, host) == "its terminal may still run"
    assert host.asked == [("tui", "app-server")]


def test_a_member_with_no_terminal_is_not_refused_for_a_silent_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from mobe.core.app.terminals import members

    host = _Host(None)
    monkeypatch.setattr(members, "member_supervisor", lambda _app: host)
    port = AppMemberEffectPort(SimpleNamespace(), facts_port=DictLocalMemberFacts({}))
    try:
        port._note_launch(_INTENT, SimpleNamespace(headless=True, harness="claude"))
        assert port._left_of(_INTENT, _HARNESSES, "foo", "helper") is None
        port._note_launch(_INTENT, SimpleNamespace(headless=False, harness="claude"))
        assert port._left_of(_INTENT, _HARNESSES, "foo", "helper") == "its terminal may still run"
    finally:
        port.close()
