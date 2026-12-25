"""``agent.list`` and ``agent.cell.get`` say when the user's own rules do not apply (#2982).

The rules mobe wrote itself get no notice, whichever version wrote them: no
document marks them, so they are recognised by comparing with every set a
version has written.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from mobe.core.domain.cells.model import CellMember
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _cell,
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
    claude_with_default_rules,
    default_rules,
    document,
    own_ref,
    reconciled,
    start,
    stop,
    switched_from_claude,
)


def _listed(app: Any) -> Any:
    [row] = [row for row in app.handle("agent.list", {})["agents"] if row["actor"] == NAME]
    return row.get("rulesNotApplied")


def _shown(app: Any) -> Any:
    return app.handle("agent.cell.get", {"name": NAME}).get("rulesNotApplied")


def _old_document(app: Any, **rules: list[str]) -> None:
    """Write as another device would: the save entry of this one does not see it."""

    reconciled(app, _set_rules(app, NAME, **rules).revision)


@pytest.mark.parametrize("harness", UNSUPPORTED)
def test_own_rules_are_reported_in_both_places(rig: Any, harness: str) -> None:
    app, launcher = rig
    claude_with_default_rules(app)
    stop(app)
    _old_document(app, allow=default_rules()["allow"], deny=[*default_rules()["deny"], OWN_DENY])
    start(app, harness)
    assert launcher.launches[-1][0].harness == harness and launcher.launches[-1][2].running
    [shown] = _shown(app)
    assert _listed(app) == [shown]
    assert shown["member"] == own_ref(app) and shown["harness"] == harness
    assert own_ref(app) in shown["message"] and f"{harness} does not support them" in shown["message"]
    assert "mobe agent cell apply" in shown["message"]


def test_one_default_rule_removed_counts_as_the_users_own(rig: Any) -> None:
    app, _launcher = rig
    claude_with_default_rules(app)
    stop(app)
    _old_document(app, allow=default_rules()["allow"], deny=default_rules()["deny"][1:])
    start(app, "codex")
    assert _listed(app) and _shown(app)


@pytest.mark.parametrize("version", ("current", *SEEDED_BEFORE))
def test_the_rules_of_every_version_get_no_notice(rig: Any, version: str) -> None:
    app, _launcher = rig
    switched_from_claude(app, "codex")
    _old_document(app, **(default_rules() if version == "current" else SEEDED_BEFORE[version]))
    assert _listed(app) is None and _shown(app) is None


@pytest.mark.parametrize("rules", [
    {"allow": SEEDED_BEFORE["releases"]["allow"], "deny": SEEDED_BEFORE["first"]["deny"]},
    {"allow": SEEDED_BEFORE["releases"]["allow"]},
    {"deny": SEEDED_BEFORE["releases"]["deny"]},
], ids=["two-versions", "only-allow", "only-deny"])
def test_a_pair_no_version_wrote_as_a_whole_is_the_users_own(rig: Any, rules: dict[str, list[str]]) -> None:
    app, _launcher = rig
    switched_from_claude(app, "codex")
    _old_document(app, **rules)
    assert _listed(app) and _listed(app) == _shown(app)


@pytest.mark.parametrize("missing", ["snapshot", "member"])
def test_the_notice_does_not_need_a_running_snapshot(
    rig: Any, monkeypatch: pytest.MonkeyPatch, missing: str,
) -> None:
    app, _launcher = rig
    switched_from_claude(app, "codex")
    _old_document(app, deny=[OWN_DENY])
    registry = app._cell_actor_registry
    empty = None if missing == "snapshot" else replace(
        registry.snapshot(app.agents.get(NAME).cell_id), members=(),
    )
    monkeypatch.setattr(registry, "snapshot", lambda _cell_id: empty)
    answer = app.handle("agent.cell.get", {"name": NAME})
    assert not (answer["snapshot"] or {}).get("members")
    assert [row["member"] for row in answer["rulesNotApplied"]] == [own_ref(app)]


def test_no_notice_without_rules_or_on_claude(rig: Any) -> None:
    app, _launcher = rig
    start(app, "codex")
    assert _listed(app) is None
    stop(app)
    start(app, "claude")
    _old_document(app, deny=[OWN_DENY])
    assert _listed(app) is None and _shown(app) is None


def test_the_notice_goes_with_the_rules(rig: Any) -> None:
    app, _launcher = rig
    switched_from_claude(app, "codex")
    _old_document(app, deny=[OWN_DENY])
    assert _listed(app)
    _old_document(app)
    assert _listed(app) is None and _shown(app) is None
    assert _cell(app, NAME)[2].param("cell.members")[own_ref(app)] == {}


def test_a_second_member_is_judged_by_its_running_program(rig: Any) -> None:
    """Its launch row still names claude after the document moved it to codex."""

    app, launcher = rig
    claude_with_default_rules(app)
    row = HarnessLaunchSpec(
        "claude", NAME, True, cwd=app.test_workspace, command=("/usr/bin/claude",), member="editor",
    )
    app.desired_state.upsert_harness(row)

    def declare(kind: str) -> None:
        cell = document(app)
        params = cell["params"]
        members = {**params["cell.members"], "editor": {"kind": kind, "deny": [OWN_DENY]}}
        refs = [member for member in cell["members"] if member["ref"] != "editor"]
        runtime, _agent, current = _cell(app, NAME)
        runtime.update(
            current.cell_id,
            members=tuple(CellMember(item["ref"], item["role"]) for item in refs) + (CellMember("editor", "harness"),),
            params={**params, "cell.entry": own_ref(app), "cell.members": members},
            expect_revision=current.revision,
        )

    def runs(program: str) -> bool:
        return any(
            item.harness_id == f"{program}:editor" and item.running
            for item in app._harnesses.actor.read_harnesses()
        )

    declare("claude")
    wait_until(lambda: runs("claude"), timeout=10.0)
    assert _listed(app) is None and _shown(app) is None
    declare("codex")
    wait_until(lambda: runs("codex") and not runs("claude"), timeout=10.0)
    app.desired_state.upsert_harness(row)
    [shown] = _shown(app)
    assert _listed(app) == [shown]
    assert (shown["member"], shown["harness"]) == ("editor", "codex")
