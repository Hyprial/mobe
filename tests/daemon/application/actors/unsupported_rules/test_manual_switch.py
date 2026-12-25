"""A program started by hand is checked before its rules count as in force (#2993).

Reconcile used to keep what it had verified for the program that ran before a
manual switch to another program and back.  A save that returned to those old
rules was then taken as already in force.  A check adopts a program that runs
what is wanted, restarts one that does not once, and says so when it cannot
tell.  A program the document does not name is left to the user.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.composition.cells import nudge_member_reconcile
from mobe.core.domain.cells.reconcile import CellReconcileState
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    REFUSE_RULE,
    _cell,
    _digest,
    _member,
    rig as rig,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

from .support import (
    NAME,
    OWN_DENY,
    claude_with_default_rules,
    default_rules,
    launched_rules,
    own_ref,
    reconciled,
    running,
    save,
    start,
    stop,
    with_member,
)


def _state(app: Any) -> Any:
    return app._cell_reconcile_coordinator.snapshot(_cell(app, NAME)[2].cell_id)


def _in_force(app: Any, allow: list[str], deny: list[str]) -> None:
    cell_id = _cell(app, NAME)[2].cell_id
    wait_until(
        lambda: (member := _member(app, cell_id)).policy_digest == _digest(allow, deny)
        and member.phase.value == "ready" and member.last_error is None,
        timeout=10.0,
    )


def _rules_changed_on_codex(app: Any, kind: str | None, **rules: list[str]) -> None:
    claude_with_default_rules(app)
    if kind is not None:
        reconciled(app, save(app, params=with_member(app, kind=kind))["revision"])
    stop(app)
    start(app, "codex")
    reconciled(app, save(app, params=with_member(app, **rules))["revision"])
    stop(app)


@pytest.mark.parametrize("kind", [None, "claude"], ids=["no-program-named", "claude-named"])
def test_rules_put_back_after_a_switch_and_return_are_applied(rig: Any, kind: str | None) -> None:
    app, launcher = rig
    rules = default_rules()
    changed = [*rules["deny"], OWN_DENY]
    _rules_changed_on_codex(app, kind, deny=changed)
    before = len(launcher.launches)
    start(app, "claude")
    _in_force(app, rules["allow"], changed)
    assert len(launcher.launches) == before + 1
    assert launched_rules(launcher)["disallowedTools"] == changed

    save(app, params=with_member(app, deny=rules["deny"]))
    _in_force(app, rules["allow"], rules["deny"])
    assert launched_rules(launcher)["disallowedTools"] == rules["deny"]
    assert len(launcher.launches) == before + 2 and running(app) == [f"claude:{NAME}"]


@pytest.mark.parametrize("kind", [None, "claude"], ids=["no-program-named", "claude-named"])
def test_a_switch_by_hand_neither_degrades_nor_restarts(rig: Any, kind: str | None) -> None:
    app, launcher = rig
    claude_with_default_rules(app)
    if kind is not None:
        reconciled(app, save(app, params=with_member(app, kind=kind))["revision"])
    stop(app)
    start(app, "codex")
    reconciled(app, _state(app).revision)
    assert _state(app).state is CellReconcileState.ACTIVE
    assert len(launcher.launches) == 2 and running(app) == [f"codex:{NAME}"]


def test_a_program_that_cannot_be_checked_is_reported_and_left_alone(
    rig: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, launcher = rig
    rules = default_rules()
    _rules_changed_on_codex(app, None, deny=[*rules["deny"], OWN_DENY])
    before = len(launcher.launches)
    monkeypatch.setattr(type(app._cell_reconcile_effects), "_live_digest", lambda *_args: None)
    start(app, "claude")
    cell_id = _cell(app, NAME)[2].cell_id
    wait_until(lambda: "could not confirm" in (_member(app, cell_id).last_error or ""), timeout=10.0)
    assert _state(app).state is CellReconcileState.DEGRADED
    assert _member(app, cell_id).policy_digest is None
    assert len(launcher.launches) == before + 1 and running(app) == [f"claude:{NAME}"]


def test_a_program_that_never_takes_the_rules_is_restarted_once(rig: Any) -> None:
    app, launcher = rig
    rules = default_rules()
    _rules_changed_on_codex(app, None, allow=[*rules["allow"], REFUSE_RULE])
    before = len(launcher.launches)
    start(app, "claude")
    cell_id = _cell(app, NAME)[2].cell_id
    wait_until(lambda: "different policy digest" in (_member(app, cell_id).last_error or ""), timeout=10.0)
    assert _state(app).state is CellReconcileState.DEGRADED
    launched = len(launcher.launches)
    assert launched - before == 3, "the start by hand, one restart, and the return to what ran before"
    app._cell_reconcile_coordinator.on_index((_cell(app, NAME)[2],))
    reconciled(app, _state(app).revision)
    assert len(launcher.launches) == launched and running(app) == [f"claude:{NAME}"]


@pytest.mark.parametrize(("member", "kind", "started", "checked"), [
    (None, None, "codex", True), (NAME, "claude", "claude", True), (None, "claude", "codex", False),
    ("editor", None, "codex", True), ("editor", "codex", "codex", True), ("editor", "claude", "codex", False),
])
def test_only_a_program_the_document_allows_is_checked(
    rig: Any, member: str | None, kind: str | None, started: str, checked: bool,
) -> None:
    app, _launcher = rig
    start(app, "claude")
    ref = own_ref(app) if member in (None, NAME) else member
    told: list[Any] = []
    cell = SimpleNamespace(param=lambda name: {ref: {} if kind is None else {"kind": kind}}
                           if name == "cell.members" else None)
    stand_in = SimpleNamespace(
        agents=app.agents,
        _cell_runtime=SimpleNamespace(lookup=lambda _cell_id: cell),
        _cell_reconcile_coordinator=SimpleNamespace(
            on_index=lambda cells, recheck=(): told.append((cells, tuple(recheck)))),
    )
    nudge_member_reconcile(stand_in, NAME, started, member)
    assert told == [((cell,), (ref,) if checked else ())]
