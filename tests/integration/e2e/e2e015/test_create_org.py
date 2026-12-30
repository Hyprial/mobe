"""``IsolatedDaemon.create_org`` returns the id, and shows the answer when no organization was made."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "contract" / "e2e"))

from _daemon_runner import IsolatedDaemon  # noqa: E402


def _daemon(answer: dict[str, Any]) -> tuple[IsolatedDaemon, list[tuple[Any, ...]]]:
    daemon, calls = object.__new__(IsolatedDaemon), []

    def command(*args: str, exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
        calls.append((*args, exits))
        return answer

    daemon.command = command
    return daemon, calls


def test_an_organization_that_is_there_counts_although_the_command_exits_1() -> None:
    daemon, calls = _daemon({"ok": False, "org": "group-1", "published": False})
    assert daemon.create_org("one") == "group-1"
    assert calls == [("org", "create", "one", "--json", (0, 1))]


def test_a_refusal_is_shown() -> None:
    daemon, _calls = _daemon({"ok": False, "code": "unavailable", "data": {"leg": "org-registry-claim"}})
    with pytest.raises(AssertionError, match="made no organization: .*unavailable.*org-registry-claim"):
        daemon.create_org("one")
