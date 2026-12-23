"""A cell that changes between the last check and the write of ``agent.reset`` (#1741).

The member starts with the default rules in reverse order: they are not custom, and the
daemon's own seeding thread leaves a member with rules alone, so only the test edits the cell.
"""

from __future__ import annotations

import pytest

from mobe.core.app.application.actors.agents_admin.main_agent import reset as reset_module
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.main_agent.reset_preview.test_removed_items import (
    ALLOW,
    DENY,
    LATE_STALE,
    app as app,
    arrange,
)
from tests.daemon.application.actors.main_agent.test_reset import call, reset
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)


def cell_of(app):
    return call(app, "agent.cell.get", {"name": "worker"})["cell"]


def seed_default_rules(app, write):
    cell = cell_of(app)
    ref = app.agents.require("worker").uri
    rules = {ref: {"kind": "claude", "allow": ALLOW, "deny": DENY}}
    write({"name": "worker", "expectedRevision": cell["revision"],
           "params": {**cell["params"], "cell.members": rules}})


def edit_responsibility(app, write, text="Reviews notes."):
    cell = cell_of(app)
    write({"name": "worker", "expectedRevision": cell["revision"],
           "params": {**cell["params"], "responsibility": text}})


@pytest.mark.parametrize("edit", [seed_default_rules, edit_responsibility])
@pytest.mark.parametrize("step", ["check", "write"])
def test_an_edit_that_removes_nothing_new_does_not_refuse_the_reset(app, monkeypatch, edit, step):
    call(app, "agent.create", {"name": "worker"})
    device = app.agents.require("worker").machine
    arrange(app, {"allow": list(reversed(ALLOW)), "deny": list(reversed(DENY))})
    write, check, edits = app.agent_cell_update, reset_module.check_agent_cell_update, []

    def edit_once():
        if not edits:
            edits.append(cell_of(app)["revision"])
            edit(app, write)
            assert cell_of(app)["revision"] == edits[0] + 1

    def edit_then_write(update, *, trusted_message_origin):
        edit_once()
        return write(update, trusted_message_origin=trusted_message_origin)

    def edit_then_check(owner, update):
        edit_once()
        return check(owner, update)

    if step == "write":
        monkeypatch.setattr(app, "agent_cell_update", edit_then_write)
    else:
        monkeypatch.setattr(reset_module, "check_agent_cell_update", edit_then_check)
    preview, result = reset(app, "worker")
    assert edits and result["reset"] is True and result["cleared"] == preview["clears"]
    cell = cell_of(app)
    assert cell["members"] == [{"ref": preview["actor"], "role": "harness"}]
    kept = {"agent.device": device}
    if edit is edit_responsibility:
        kept["responsibility"] = "Reviews notes."
    assert cell["params"] == kept


def test_a_member_added_during_the_early_check_is_refused_before_the_agent_stops(app, monkeypatch):
    call(app, "agent.create", {"name": "worker"})
    rules = {"allow": ALLOW, "deny": DENY}
    arrange(app, rules)
    check, stops = reset_module.check_agent_cell_update, []

    def edit_then_check(owner, update):
        arrange(app, rules, extra=("worker-codex",))
        return check(owner, update)

    monkeypatch.setattr(reset_module, "check_agent_cell_update", edit_then_check)
    monkeypatch.setattr(app, "_stop_agent_runtime", lambda actor, *, keep: stops.append(actor))
    with pytest.raises(DaemonRequestError) as caught:
        reset(app, "worker")
    assert caught.value.code == "PREVIEW_STALE"
    assert "may have been stopped" not in str(caught.value) and stops == []
    assert {"ref": "worker-codex", "role": "harness"} in cell_of(app)["members"]


def test_a_cell_that_keeps_changing_needs_a_new_preview(app, monkeypatch):
    call(app, "agent.create", {"name": "worker"})
    arrange(app, {"allow": ALLOW, "deny": DENY})
    write, tries = app.agent_cell_update, []

    def always_edited(update, *, trusted_message_origin):
        tries.append(update["expectedRevision"])
        edit_responsibility(app, write, f"Edit {len(tries)}.")
        return write(update, trusted_message_origin=trusted_message_origin)

    monkeypatch.setattr(app, "agent_cell_update", always_edited)
    with pytest.raises(DaemonRequestError) as caught:
        reset(app, "worker")
    assert (caught.value.code, str(caught.value)) == ("PREVIEW_STALE", LATE_STALE)
    assert len(tries) == reset_module.CELL_ATTEMPTS
    assert cell_of(app)["params"]["responsibility"] == f"Edit {len(tries)}."
