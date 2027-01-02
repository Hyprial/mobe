"""agent.start is the only authority to change custody or launch a relay."""

import json

import pytest

from mobe.kernel import DaemonRequestError, connect_local_ipc
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.harnesses.external.link.test_wire import Host, wait_for
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from .rig import external, supervised as supervised, status
from .support import operator as operator


@pytest.mark.parametrize("existing", ["new", "owned", "legacy"])
def test_launch(supervised, existing):
    rig = supervised
    app = rig.app
    old = None
    if existing != "new":
        caps = {"custody": "external", "attached": False} if existing == "legacy" else {}
        old = app.agents.create("foo", capabilities=caps, preferred_harness="claude", model="saved",
                                cwd=app.test_workspace)
    request = external(rig, oldStopped=existing == "legacy")
    reply = app.start_agent(request)
    assert reply["ok"] and reply["accepted"]
    assert "sessionRef" not in reply and not rig.launcher.launches
    record = app.agents.require("foo")
    if old:
        assert record.entity_token == old.entity_token and record.uri == old.uri
        assert record.preferred_harness == "claude" and record.model == "saved"
    if existing == "legacy":
        assert record.capabilities["custody"] == "daemon" and "attached" not in record.capabilities
    connector = app._member_terminal_connector
    wait_for(lambda: connector.communication(record.uri))
    process = connector.communication(record.uri)
    state = app.desired_state.load()
    assert len(state.harnesses) == 1
    assert state.harnesses[0].session_ref is not None
    assert state.harnesses[0].session_ref == process.spec.session_ref
    assert process._launch_current()
    assert process._identity()
    wait_for(lambda: process._listening or (process.bind_if_confirmed() or process._listening))
    row, = app.desired_state.load().harnesses
    assert row.harness == "external" and row.connector_version == request["connector"]["version"]
    assert row.session_ref and app._worker_session_ref(record.uri) == row.session_ref
    rig.supervisor.report(process.observed.launch_id, "blocked")
    before = status(rig)
    assert before["state"] == "offline" and before["version"] == row.connector_version
    assert before["endpoint"] and row.session_ref not in json.dumps(before)
    with connect_local_ipc(process.relay.path, 3) as stream:
        host = Host(stream, rig.signer)
        assert host.ask("open")["result"]["connected"]
        assert status(rig)["state"] == "online"
        assert app.start_agent(request)["accepted"] and len(rig.supervisor.launches) == 1
        assert status(rig, operation="connect")["state"] == "online"
    wait_for(lambda: status(rig)["state"] == "offline")
    assert not rig.supervisor.removed


@pytest.mark.parametrize("invalid", [
    {"args": ["extra"]}, {"model": "new"}, {"provider": "tool"}, {"mode": "headless"},
    {"member": "bob"}, {"cwd": "/tmp"}, {"sessionRef": "x"}, {"command": ["test"]},
    {"connector": {}}, {"effort": "high"}, {"ignoreStoredHarnessArgs": True},
])
def test_deny_ambiguous_or_unverified_starts(supervised, invalid):
    rig = supervised
    with pytest.raises(DaemonRequestError):
        rig.app.start_agent({**external(rig), **invalid})
    assert not rig.store.path.exists()
    assert not rig.app.agents.get("foo") and not rig.supervisor.launches


def test_raw_lifecycle_start_cannot_choose_an_external_program(supervised):
    rig = supervised
    with pytest.raises(DaemonRequestError):
        rig.app._ipc_lifecycle_start("lifecycle.start", {
            "name": "foo", "provider": "external", "headless": False, "connectorVersion": "a" * 32,
        })
    assert not rig.app.agents.get("foo") and not rig.supervisor.launches


def test_selection_version_survives_an_interrupted_lifecycle(supervised):
    from mobe.core.app.lifecycle_manager.steps import _spec_from_payload, _spec_payload
    from mobe.kernel import HarnessLaunchSpec

    rig = supervised
    rig.app.agents.create("foo")
    spec = HarnessLaunchSpec("external", "foo", False, connector_version="a" * 32)
    saved = rig.app._lifecycle_spec(spec)
    assert _spec_from_payload(_spec_payload(saved)).harness.connector_version == spec.connector_version
