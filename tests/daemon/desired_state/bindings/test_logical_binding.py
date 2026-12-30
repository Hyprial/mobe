"""The binding and its durable receipt preserve the exact logical selection."""

import json

import pytest

from mobe.core.runtime.agent.desired_state.bindings.models import ModelBindingError
from mobe.core.runtime.agent.desired_state.store import DesiredStateStore


def _record(**changes):
    return {"schemaVersion": 2, "harness": "pi", "model": "group/work", "intentDigest": "a" * 64, **changes}


def _seed(store, configuration, *, wrapped):
    """The rows an older version left for a saved model of one member."""

    store.save(store.load())
    candidate = configuration if not wrapped else {
        "$schema": "mobe-model-operation/v2", "configuration": configuration,
        "coordination": {"schemaVersion": 1, "cellId": "c.one", "expectedRevision": 1, "previousIntent": {},
                         "phase": "applied", "observedRevision": 2},
    }
    with store.state_db.transaction() as db:
        db.execute("UPDATE root_state SET schema_version=4")
        db.execute("INSERT INTO model_bindings VALUES('a.fixture','member','mb.one',1,?,'op')",
                   (json.dumps(configuration),))
        db.execute("INSERT INTO model_binding_operations VALUES('a.fixture','member','op',?,0,'mb.one',?,'finalized',1)",
                   ("b" * 64, json.dumps(candidate)))
        db.execute(
            "INSERT INTO harnesses(harness,name,member,headless,args_json,ownership,command_json,model,model_vendor,"
            "status,model_binding_json) VALUES('pi','worker','worker',0,'[]','managed','[]',?,?,'stopped',?)",
            (configuration["model"], "vendor" if "authKind" in configuration else None,
             json.dumps({"bindingRef": "mb.one", "bindingRevision": 1})),
        )


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("mode", ["headless", "interactive"])
def test_a_record_with_a_run_mode_keeps_its_model_and_loses_the_mode(tmp_path, mode, wrapped):
    path = tmp_path / "desired.json"
    _seed(DesiredStateStore(path), _record(mode=mode), wrapped=wrapped)
    store = DesiredStateStore(path)
    binding = store.model_binding_store.status("a.fixture", "member").binding
    assert binding.configuration.to_json() == _record()
    store.save(store.load())
    assert store.load().model_bindings == (binding,)
    assert store.load().harnesses[0].model_binding["bindingRef"] == binding.binding_ref
    following = store.model_binding_store.prepare("a.fixture", "member", "next", 1, _record(model="group/other"))
    assert following.binding_ref == binding.binding_ref


@pytest.mark.parametrize("wrapped", [False, True])
def test_a_saved_connection_is_dropped_and_the_agent_stays(tmp_path, wrapped):
    path = tmp_path / "desired.json"
    _seed(DesiredStateStore(path), {
        "authKind": "connection", "connectionRef": "ref", "configRevision": 1, "model": "hy4-flash",
        "harness": "pi", "mode": "headless", "intentDigest": "a" * 64,
    }, wrapped=wrapped)
    store = DesiredStateStore(path)
    state = store.load()
    assert state.model_bindings == state.model_binding_operations == ()
    row, = state.harnesses
    assert (row.name, row.model, row.model_provider, row.model_binding) == ("worker", None, None, None)
    assert DesiredStateStore(path).load() == state
    first = store.model_binding_store.prepare("a.fixture", "member", "again", 0, _record())
    assert first.phase == "prepared"


def test_logical_binding_and_receipt_roundtrip_without_authentication(tmp_path):
    store = DesiredStateStore(tmp_path / "desired.json")
    candidate = _record()
    args = ("a.fixture", "member", "operation", 0, candidate)
    prepared = store.model_binding_store.prepare(*args)
    done = store.model_binding_store.finalize(*args[:3], prepared.request_digest, 0)
    reopened = DesiredStateStore(store.legacy_path)
    assert reopened.model_binding_store.prepare(*args) == done
    binding = reopened.model_binding_store.status(*args[:2]).binding
    assert binding.configuration.to_json() == done.candidate.to_json() == candidate
    assert reopened.load().model_bindings == (binding,)
    for change in (
        {"schemaVersion": 3},
        {"connectionRef": "ref"},
        {"model": " group/work"},
    ):
        with pytest.raises(ModelBindingError):
            reopened.model_binding_store.prepare(
                *args[:2], "next", 1, candidate | change
            )
