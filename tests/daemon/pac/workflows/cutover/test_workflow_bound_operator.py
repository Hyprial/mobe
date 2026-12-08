"""A human-started workflow keeps its original creator through UID cutover and replay."""

import pytest
import yaml

from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.support.golden.app import BETA, OWNER_USER, golden_daemon as golden_daemon


@pytest.mark.parametrize("key", [None, "operator-workflow-key"])
def test_pre_cutover_workflow_replays_with_its_original_creator(golden_daemon, monkeypatch, key):
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    document = yaml.safe_dump({
        "version": 2, "name": "old-request",
        "nodes": [{"id": "review", "role": "review", "owner": BETA, "task": "review"}],
    })
    request = {"actor": OWNER_USER, "yaml": document}
    if key is not None:
        request["operationKey"] = key
    old = app.handle("workflow.start", request)["runId"]
    pin_owner(app, monkeypatch)
    assert app.handle("workflow.start", request)["runId"] == old
    status = app.handle("workflow.status", {"actor": OWNER_USER, "runId": old})
    assert status["sender"] == OWNER_USER
    app.handle("workflow.cancel", {"actor": OWNER_USER, "runId": old})


def test_new_workflow_pins_bound_creator_before_dispatch(golden_daemon, monkeypatch):
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    pin_owner(app, monkeypatch)
    document = yaml.safe_dump({
        "version": 2, "name": "bound-request",
        "nodes": [{"id": "review", "role": "review", "owner": BETA, "task": "review"}],
    })
    run = app.handle("workflow.start", {"actor": OWNER_USER, "yaml": document})["runId"]
    status = app.handle("workflow.status", {"actor": OWNER_USER, "runId": run})
    assert status["sender"] == BOUND_TARGET
    monkeypatch.setattr(app, "user_id", None)
    daemon.workflow_tick()
    dispatch, = app._inbox.pending_messages(BETA)
    assert dispatch.sender == BOUND_TARGET
    pin_owner(app, monkeypatch, "renamed")
    app.handle("workflow.cancel", {"actor": "user:renamed", "runId": run})
