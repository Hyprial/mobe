"""``agent.reset`` keeps an Agent's platform (adapter) members and says so.

Reset clears how the Agent runs, not where it is reachable: adapter members,
their ``cell.members`` data and the connections to them stay, and ``adapters``
is listed as kept only when the Agent has one.  Extra harness members still go.
"""

from __future__ import annotations

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.main_agent.test_reset import (
    app as app,
    call,
    golden_daemon as golden_daemon,
    reset,
)

PLATFORM = {"ref": "lark:ops", "role": "adapter"}


def cell_of(app, name="worker"):
    return call(app, "agent.cell.get", {"name": name})["cell"]


def arrange(app, *, platform=True, connections=()):
    """A worker with an extra harness member and, by default, one platform member."""

    call(app, "agent.create", {"name": "worker"})
    cell = cell_of(app)
    ref = app.agents.require("worker").uri
    members = [{"ref": ref, "role": "harness"}, {"ref": "worker-codex", "role": "harness"}]
    details = {ref: {"kind": "claude", "model": "sonnet"}, "worker-codex": {"kind": "codex"}}
    if platform:
        members.append(PLATFORM)
        details["lark:ops"] = {"adapter": "ops"}
    params = {**cell["params"], "cell.entry": ref, "cell.members": details, "responsibility": "Writes notes."}
    if connections:
        params["cell.connections"] = [{**item, "from": item.get("from", ref)} for item in connections]
    call(app, "agent.cell.update", {
        "name": "worker", "expectedRevision": cell["revision"], "members": members, "params": params,
    })
    return ref


def test_reset_keeps_platform_members_and_their_connections(app):
    pushes = [{"on": "user", "to": "lark:ops", "route": "oc_demo"}]
    ref = arrange(app, connections=pushes)
    preview, result = reset(app, "worker")
    assert "adapters" in preview["keeps"] and result["kept"] == preview["keeps"]
    cell = cell_of(app)
    assert cell["members"] == [{"ref": ref, "role": "harness"}, PLATFORM]
    assert cell["params"]["cell.members"]["lark:ops"] == {"adapter": "ops"}
    assert cell["params"]["cell.connections"] == [{"from": ref, **pushes[0]}]
    assert "cell.entry" not in cell["params"]
    assert cell["params"]["responsibility"] == "Writes notes."


def test_reset_without_a_platform_does_not_mention_one(app):
    ref = arrange(app, platform=False)
    preview, result = reset(app, "worker")
    assert "adapters" not in preview["keeps"] and "adapters" not in result["kept"]
    assert cell_of(app)["members"] == [{"ref": ref, "role": "harness"}]


def test_a_second_reset_leaves_the_cell_alone(app):
    arrange(app)
    reset(app, "worker")
    before = cell_of(app)
    preview, _result = reset(app, "worker")
    assert "adapters" in preview["keeps"]
    assert (cell_of(app)["members"], cell_of(app)["params"]) == (before["members"], before["params"])


@pytest.mark.parametrize("connection", [
    {"on": "done", "to": "worker-codex"},
    {"from": "worker-codex", "on": "user", "to": "lark:ops"},
], ids=["to-extra-harness", "from-extra-harness-to-platform"])
def test_a_connection_of_a_removed_harness_member_is_still_refused(app, connection):
    arrange(app, connections=[connection])
    before = cell_of(app)["members"]
    with pytest.raises(DaemonRequestError) as caught:
        reset(app, "worker")
    assert caught.value.code == "INVALID_ARGUMENT" and "worker-codex" in str(caught.value)
    assert cell_of(app)["members"] == before
