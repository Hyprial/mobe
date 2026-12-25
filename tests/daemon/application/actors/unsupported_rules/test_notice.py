"""``agent.list`` and ``agent.cell.get`` say when the user's own rules do not apply (#2982).

The rules mobe wrote itself get no notice, whichever version wrote them: no
document marks them, so they are recognised by comparing with every set a
version has written.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _cell,
    _set_rules,
    rig as rig,
)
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
