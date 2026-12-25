"""A save that does not touch a member's own settings never stops or restarts its program (#2982).

Before the change the rules mobe itself had written for Claude stopped the
program an Agent was switched to at the next save of anything, removed its
launch row and left it down.  Saves that do change the member still apply.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.daemon.application.actors.harness_args_lifecycle import test_policy_reconcile as policy_rig
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _cell,
    _member,
    _rows,
    _set_rules,
    rig as rig,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

from .support import (
    SEEDED_BEFORE,
    NAME,
    OWN_DENY,
    UNSUPPORTED,
    bind_platform,
    claude_with_default_rules,
    default_rules,
    document,
    launched_rules,
    own_ref,
    reconciled,
    rename,
    running,
    save,
    start,
    stop,
    switched_from_claude,
    with_member,
)


def _only_program_is_untouched(app: Any, launcher: Any, harness: str, launches: int) -> None:
    assert len(launcher.launches) == launches
    assert launcher.launches[-1][0].harness == harness
    assert launcher.launches[-1][2].running is True
    assert running(app) == [f"{harness}:{NAME}"]
    assert any(spec.name == NAME for spec in app.desired_state.load().harnesses)


@pytest.mark.parametrize("harness", ("claude", *UNSUPPORTED))
def test_a_rename_and_a_platform_leave_the_program_running(rig: Any, harness: str) -> None:
    app, launcher = rig
    if harness == "claude":
        claude_with_default_rules(app)
    else:
        start(app, harness)
    for change in (rename, bind_platform):
        reconciled(app, change(app)["revision"])
        _only_program_is_untouched(app, launcher, harness, 1)


@pytest.mark.parametrize("harness", UNSUPPORTED)
def test_a_program_switched_to_from_claude_survives_both_saves(rig: Any, harness: str) -> None:
    app, launcher = rig
    switched_from_claude(app, harness)
    for change in (rename, bind_platform):
        reconciled(app, change(app)["revision"])
        _only_program_is_untouched(app, launcher, harness, 2)
    assert {key: document(app)["params"]["cell.members"][own_ref(app)][key] for key in ("allow", "deny")} == (
        default_rules()
    )


@pytest.mark.parametrize("harness", UNSUPPORTED)
def test_removing_the_unused_rules_leaves_the_program_running(rig: Any, harness: str) -> None:
    app, launcher = rig
    switched_from_claude(app, harness)
    reconciled(app, save(app, params=with_member(app, allow=None, deny=None))["revision"])
    _only_program_is_untouched(app, launcher, harness, 2)
    assert not {"allow", "deny"} & set(document(app)["params"]["cell.members"][own_ref(app)])


def test_the_rules_apply_again_back_on_claude(rig: Any) -> None:
    app, launcher = rig
    switched_from_claude(app, "codex")
    assert launched_rules(launcher) is None
    reconciled(app, rename(app)["revision"])
    stop(app)
    start(app, "claude")
    rules = default_rules()
    assert launched_rules(launcher) == {"allowedTools": rules["allow"], "disallowedTools": rules["deny"]}


def test_saved_start_arguments_wait_for_the_next_start(rig: Any) -> None:
    app, launcher = rig
    claude_with_default_rules(app)
    stored = app.handle("agent.harness-args.get", {"name": NAME})["harnessArgs"]
    revision = document(app)["revision"]
    changed = app.handle("agent.harness-args.set", {
        "name": NAME, "harness": "claude", "args": ["--verbose"], "expectedHarnessArgs": stored,
    })
    assert changed["changed"] is True and document(app)["revision"] == revision
    _only_program_is_untouched(app, launcher, "claude", 1)
    reconciled(app, rename(app)["revision"])
    _only_program_is_untouched(app, launcher, "claude", 1)
    stop(app)
    start(app, "claude")
    assert "--verbose" in launcher.launches[-1][0].args


def test_an_agent_the_user_stopped_stays_stopped_after_a_save(rig: Any) -> None:
    app, launcher = rig
    claude_with_default_rules(app)
    stop(app)
    for change in (rename, bind_platform):
        reconciled(app, change(app)["revision"])
    assert running(app) == [] and len(launcher.launches) == 1
    assert not any(spec.name == NAME for spec in app.desired_state.load().harnesses)


def test_changed_rules_still_restart_claude(rig: Any) -> None:
    app, launcher = rig
    claude_with_default_rules(app)
    deny = [*default_rules()["deny"], OWN_DENY]
    save(app, params=with_member(app, deny=deny))
    wait_until(lambda: len(launcher.launches) == 2 and launcher.launches[-1][2].running, timeout=10.0)
    assert launched_rules(launcher)["disallowedTools"] == deny
    assert launcher.launches[0][2].running is False


@pytest.mark.parametrize("model", ("sonnet", "connection-b/sonnet"), ids=["model", "connection"])
def test_a_changed_model_or_connection_still_restarts(rig: Any, model: str) -> None:
    app, launcher = rig
    claude_with_default_rules(app)
    save(app, params=with_member(app, kind="claude", model=model))
    wait_until(lambda: len(launcher.launches) == 2 and launcher.launches[-1][2].running, timeout=10.0)
    assert launcher.launches[-1][0].model == model
    assert launcher.launches[0][2].running is False


@pytest.mark.parametrize("harness", UNSUPPORTED)
def test_an_agent_left_down_without_a_launch_row_starts_again(rig: Any, harness: str) -> None:
    """The state an earlier version left: rules in the document, no program, no launch row."""

    app, launcher = rig
    switched_from_claude(app, harness)
    stop(app)
    assert not any(spec.name == NAME for spec in app.desired_state.load().harnesses)
    start(app, harness)
    reconciled(app, rename(app)["revision"])
    _only_program_is_untouched(app, launcher, harness, 3)
    member = _member(app, _cell(app, NAME)[2].cell_id)
    assert member is None or "policy-unsupported" not in (member.last_error or "")


def _verified(app: Any, rules: dict[str, list[str]]) -> None:
    cell_id, digest = _cell(app, NAME)[2].cell_id, policy_rig._digest(rules["allow"], rules["deny"])
    wait_until(
        lambda: (member := _member(app, cell_id)).policy_digest == digest and member.phase.value == "ready",
        timeout=10.0,
    )


def test_rules_an_earlier_version_wrote_do_not_restart_claude_at_a_rename(rig: Any) -> None:
    app, launcher = rig
    claude_with_default_rules(app)
    old = SEEDED_BEFORE["releases"]
    assert old != default_rules()
    _set_rules(app, NAME, **old)
    _verified(app, old)
    launches, process = len(launcher.launches), launcher.launches[-1][2]
    [row] = [row for row in _rows(app, NAME) if row.running]
    answer = rename(app)
    reconciled(app, answer["revision"])
    _only_program_is_untouched(app, launcher, "claude", launches)
    assert launcher.launches[-1][2] is process
    assert [now.pid for now in _rows(app, NAME) if now.running] == [row.pid]
    assert "expectedRestarts" not in answer


def test_a_rename_applies_rules_that_are_not_in_force_and_says_why(
    rig: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, launcher = rig
    claude_with_default_rules(app)
    old = default_rules()
    new = {**old, "allow": [*old["allow"], policy_rig.REFUSE_RULE]}
    changed = save(app, params=with_member(app, **new))
    assert "expectedRestarts" not in changed
    cell_id = _cell(app, NAME)[2].cell_id
    wait_until(lambda: bool(_member(app, cell_id).last_error) and bool(running(app)), timeout=10.0)
    _verified(app, old)
    launches = len(launcher.launches)
    monkeypatch.setattr(policy_rig, "REFUSE_RULE", "accepted from now on")
    answer = rename(app)
    assert answer["expectedRestarts"] == [
        {"member": own_ref(app), "when": "now", "reason": "rules-not-in-force"},
    ]
    _verified(app, new)
    _only_program_is_untouched(app, launcher, "claude", launches + 1)
    assert launched_rules(launcher)["allowedTools"] == new["allow"]
    again = save(app, cellName="a third name")
    reconciled(app, again["revision"])
    assert "expectedRestarts" not in again
    _only_program_is_untouched(app, launcher, "claude", launches + 1)


def test_rules_saved_while_another_program_ran_apply_when_claude_returns(rig: Any) -> None:
    app, launcher = rig
    switched_from_claude(app, "codex")
    rules = {**default_rules(), "deny": [*default_rules()["deny"], OWN_DENY]}
    reconciled(app, _set_rules(app, NAME, **rules).revision)
    _only_program_is_untouched(app, launcher, "codex", 2)
    stop(app)
    start(app, "claude")
    assert launched_rules(launcher)["disallowedTools"] == rules["deny"]


@pytest.mark.parametrize("broken", ["state", "comparison"])
def test_a_save_succeeds_when_the_restart_cannot_be_worked_out(
    rig: Any, monkeypatch: pytest.MonkeyPatch, broken: str,
) -> None:
    from mobe.core.app.composition.cells import rules

    app, launcher = rig
    claude_with_default_rules(app)
    revision = document(app)["revision"]

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("not available")

    with monkeypatch.context() as patch:
        if broken == "state":
            patch.setattr(rules, "reconciled_state", lambda _app, _cell: object())
        else:
            patch.setattr(rules, "resolve_member_policy", fail)
        answer = rename(app)
    assert answer["ok"] is True and answer["revision"] == revision + 1
    assert "expectedRestarts" not in answer
    reconciled(app, answer["revision"])
    _only_program_is_untouched(app, launcher, "claude", 1)


def test_a_save_reads_no_launch_facts_while_the_rules_are_in_force(
    rig: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.core.app.composition.cells import rules

    app, _launcher = rig
    claude_with_default_rules(app)
    reads: list[Any] = []
    monkeypatch.setattr(rules, "AppLocalMemberFacts", lambda used: reads.append(used))
    assert "expectedRestarts" not in rename(app)
    assert reads == []


def test_a_restart_that_is_refused_again_is_announced_again(rig: Any) -> None:
    app, launcher = rig
    deny = policy_rig._learn_session(app, launcher)
    rules = {"allow": default_rules()["allow"], "deny": deny}
    cell_id = _cell(app, NAME)[2].cell_id
    reconciled(app, _set_rules(app, NAME, **rules).revision)
    for name in ("another name", "a third name"):
        assert "cannot resume claude session" in (_member(app, cell_id).last_error or "")
        answer = save(app, cellName=name)
        assert [row["reason"] for row in answer["expectedRestarts"]] == ["rules-not-in-force"]
        reconciled(app, answer["revision"])
        _verified(app, default_rules())
        _only_program_is_untouched(app, launcher, "claude", 1)
