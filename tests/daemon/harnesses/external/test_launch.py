"""Only a versioned, communication-only launch survives local persistence."""

from dataclasses import replace
import json
import sqlite3

import pytest

from mobe.core.app.composition.views import harness_launch_projection
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness.actor.contracts import _launch_projection, _launch_spec
from mobe.core.runtime.harness.capabilities import (
    declare, running_interactive_members, worker_spec,
)
from mobe.kernel import (
    Capability, DECLARED_HARNESSES, DesiredStateError, HarnessLaunchSpec, SupportLevel,
)


def configured():
    return HarnessLaunchSpec("external", "pilot", False, cwd="/work", session_ref="current",
                             connector_version="a" * 32)


def test_local_choice_traverses_projections_and_only_manages_its_terminal():
    spec = configured()
    assert "external" not in DECLARED_HARNESSES
    assert worker_spec([spec], "pilot") is None
    assert running_interactive_members([spec]) == (spec,)
    assert running_interactive_members([replace(spec, status="stopped")]) == ()
    views = [_launch_projection(spec), harness_launch_projection(spec)]
    for view in views:
        assert view.connector_version == spec.connector_version
        assert _launch_spec(view) == spec
        assert HarnessLaunchSpec.from_json(view.to_payload(), "test") == spec
    assert spec.to_json()["connectorVersion"] == spec.connector_version
    capabilities = declare("external", headless=False)
    assert {k for k, v in capabilities.items() if v.level != SupportLevel.UNSUPPORTED} == {
        Capability.SESSION_LIFECYCLE,
    }
    with pytest.raises(KeyError):
        declare("external", headless=True)


@pytest.mark.parametrize("overrides", (
    {"harness": "codex"}, {"headless": True}, {"args": ("--trust",)},
    {"command": ("/bin/true",)}, {"model": "provider/model"}, {"model_provider": "override"},
    {"model_binding": {"bindingRef": "saved", "bindingRevision": 7}}, {"effort": "high"},
    {"endpoint": "remote"}, {"turn_timeout_seconds": 3}, {"idle_timeout_seconds": 1},
    {"ownership": "attached"}, {"connector_version": None}, {"connector_version": 1},
    {"connector_version": "a" * 33}, {"connector_version": "z" * 32},
))
def test_communication_cannot_inherit_execution_settings(overrides):
    spec = configured()
    with pytest.raises(DesiredStateError):
        replace(spec, **overrides)
    assert spec.with_default_args(("--native",)) == spec


@pytest.mark.parametrize("changes", (
    {"provider": "external", "harness": "codex"}, {"env": {"TOKEN": "fake"}},
    {"model": "native"}, {"endpoint": "tcp"}, {"connectorVersion": None},
    {"modelBinding": {}}, {"command": ["/bin/false"]}, {"headless": True},
))
def test_deserialization_cannot_smuggle_launch_inputs(changes):
    with pytest.raises(DesiredStateError):
        HarnessLaunchSpec.from_json({**configured().to_json(), **changes}, "test")


def test_preexisting_native_table_gains_a_nullable_reference_without_rewriting_old_settings(tmp_path):
    path = tmp_path / "desired.json"
    store = DesiredStateStore(path)
    native = HarnessLaunchSpec("codex", "original", False, args=("--config", "existing"))
    store.upsert_harness(native)
    database = tmp_path / "lifecycle-operations.sqlite3"
    with sqlite3.connect(database) as db:
        if any(row[1] == "connector_version" for row in db.execute("PRAGMA table_info(harnesses)")):
            db.execute("ALTER TABLE harnesses DROP COLUMN connector_version")
    db.close()
    next_store = DesiredStateStore(path)
    assert next_store.load().harnesses == (native,)
    next_store.upsert_harness(configured())
    recovered = DesiredStateStore(path)
    specs = {s.name: s for s in recovered.load().harnesses}
    assert specs == {"original": native, "pilot": configured()}
    assert "connectorVersion" not in json.dumps(specs["original"].to_json())
    assert recovered.mark_harness_stopped("external", "pilot")
    assert recovered.load().harnesses != ()
