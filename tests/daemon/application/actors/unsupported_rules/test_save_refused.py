"""New or changed rules on a program without rule support are refused at the save (#2982)."""

from __future__ import annotations

from typing import Any

import pytest

from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import rig as rig
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

from .support import (
    NAME,
    OWN_DENY,
    UNSUPPORTED,
    claude_with_default_rules,
    default_rules,
    document,
    own_ref,
    reconciled,
    running,
    save,
    start,
    stop,
    switched_from_claude,
    with_member,
)


def _refused(app: Any, harness: str, params: dict[str, Any]) -> None:
    before = document(app)
    with pytest.raises(DaemonRequestError) as refused:
        save(app, params=params)
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT
    text = str(refused.value)
    assert f"{harness} does not support allow or deny rules" in text and own_ref(app) in text
    assert "Remove the rules you added" in text and text.endswith("Nothing was changed.")
    assert document(app) == before


@pytest.mark.parametrize("field", ("allow", "deny"))
@pytest.mark.parametrize("harness", UNSUPPORTED)
def test_new_rules_are_refused_and_the_program_keeps_running(rig: Any, harness: str, field: str) -> None:
    app, launcher = rig
    start(app, harness)
    _refused(app, harness, with_member(app, **{field: [OWN_DENY]}))
    assert running(app) == [f"{harness}:{NAME}"] and len(launcher.launches) == 1


def test_claude_accepts_and_applies_new_rules(rig: Any) -> None:
    app, launcher = rig
    claude_with_default_rules(app)
    saved = save(app, params=with_member(app, deny=[OWN_DENY]))
    reconciled(app, saved["revision"])
    assert launcher.launches[-1][1]["disallowedTools"] == [OWN_DENY]


@pytest.mark.parametrize("harness", UNSUPPORTED)
def test_a_changed_rule_of_a_former_claude_agent_is_refused(rig: Any, harness: str) -> None:
    app, launcher = rig
    switched_from_claude(app, harness)
    _refused(app, harness, with_member(app, deny=[*default_rules()["deny"], OWN_DENY]))
    assert running(app) == [f"{harness}:{NAME}"] and len(launcher.launches) == 2


def test_other_settings_and_fewer_rules_pass(rig: Any) -> None:
    app, _launcher = rig
    switched_from_claude(app, "codex")
    save(app, params={**document(app)["params"], "responsibility": "Writes notes."})
    save(app, params=with_member(app, deny=default_rules()["deny"][:1]))
    save(app, params=with_member(app, allow=None, deny=None))
    assert not {"allow", "deny"} & set(document(app)["params"]["cell.members"][own_ref(app)])


def test_a_switch_named_in_the_document_keeps_the_rules(rig: Any) -> None:
    app, launcher = rig
    claude_with_default_rules(app)
    reconciled(app, save(app, params=with_member(app, kind="codex"))["revision"])
    assert document(app)["params"]["cell.members"][own_ref(app)] == {**default_rules(), "kind": "codex"}
    assert len(launcher.launches) == 1 and launcher.launches[0][2].running is True
    assert running(app) == [f"claude:{NAME}"]


def test_a_stopped_agent_is_judged_by_the_program_it_last_ran(rig: Any) -> None:
    app, _launcher = rig
    start(app, "codex")
    stop(app)
    _refused(app, "codex", with_member(app, deny=[OWN_DENY]))


def test_a_save_that_names_claude_may_add_rules(rig: Any) -> None:
    app, _launcher = rig
    start(app, "codex")
    stop(app)
    save(app, params=with_member(app, kind="claude", deny=[OWN_DENY]))
    assert document(app)["params"]["cell.members"][own_ref(app)]["deny"] == [OWN_DENY]
