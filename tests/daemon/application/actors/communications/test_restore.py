"""Reconcile and launch only the approved member, preserving its native preferences."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.application.model_binding import admission, facts
from mobe.core.app.application.restore import _RestoreMixin
from mobe.core.app.composition.cells.member_rows.rows import live_member_digest
from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts
from mobe.core.domain.cells.reconcile.effects import (
    LocalMemberLaunchFacts, resolve_member_desired_spec,
)
from mobe.core.domain.cells.structure.parse import StructureMember
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec

from .test_selection import approve, prepare


def forbidden(*args, **kwargs):
    pytest.fail("Must not load native model settings, credentials or stored command options")


@pytest.fixture
def machine(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from mobe.core.app.application.actors.communications import Offers, Selections, Subject

    member = "agent:owner:node:a.abcdefghijklmnopqrstuvwxyz"
    record = SimpleNamespace(actor="pilot", agent_id="a.abcdefghijklmnopqrstuvwxyz", entity_token="born", is_main=False,
                             owner="owner", machine="node", uri=member)
    subject = Subject("issuer", "uid", "owner", "node", member, "born", "pilot")
    private = Ed25519PrivateKey.generate()
    offers = Offers(lambda _: private.public_key().public_bytes_raw())
    store = Selections(tmp_path)
    local = store, offers, private, [0]
    ticket = prepare(local, subject)
    intent = approve(local, subject, ticket)
    choice = store.commit(store.begin(intent))
    row = HarnessLaunchSpec("external", "pilot", False, cwd="/work", connector_version=choice.version)
    models = facts.StartupModels(DesiredState(harnesses=(row,)))
    models.bindings[record.agent_id, member] = object()
    app = SimpleNamespace(
        signer=private, owner="owner", node_id="node", state_dir=tmp_path, _communication_offers=offers,
        _bound_grantor=lambda _: ("issuer", "uid", 4), _effective_harness_args=forbidden,
        agents=SimpleNamespace(get=lambda _: record, by_agent_id=lambda _: record,
                               find_destroy_plan=lambda _: None),
        desired_state=SimpleNamespace(load=lambda: DesiredState(harnesses=(row,))),
    )
    monkeypatch.setattr(admission, "require_terminal_support", lambda _: None)
    monkeypatch.setattr(admission, "status", forbidden)
    monkeypatch.setattr(facts, "status", forbidden)
    return app, record, row, models, store, choice


def test_persisted_model_and_stored_flags_are_never_resolved_for_communication(machine):
    app, record, row, models, _, _ = machine
    assert models.matches(app, record, row)
    assert admission.pin(app, row) == row
    assert facts.launch_row(app, record, record.uri, row) == row
    assert _RestoreMixin._merge_stored_harness_args(app, (row,)) == (row,)
    launch = AppLocalMemberFacts(app).facts_for(record.agent_id, record.uri)
    assert not launch.binding_error and launch.connector_version == row.connector_version
    saved = StructureMember(record.uri, "harness", kind="codex", model="saved")
    spec, reason = resolve_member_desired_spec(record.agent_id, saved, launch)
    assert not reason and spec.to_launch_spec(record.actor) == row
    assert saved.model == "saved" and saved.kind == "codex"
    digest = live_member_digest(app, agent_id=record.agent_id, member=record.uri, live_spec=row,
                                env_ref=None, policy_digest=None)
    assert digest == spec.config_digest
    switched, _ = resolve_member_desired_spec(record.agent_id, saved, replace(launch, connector_version="b" * 32))
    assert switched.config_digest != digest


@pytest.mark.parametrize("change", [
    "revoked", "stopping", "missing", "slot", "identity", "user", "issuer", "owner", "logout",
    "main", "old", "retained", "device", "untrusted", "recreated", "member", "teardown",
])
def test_unapproved_launch_or_recovery_blocked_before_model_access(machine, change):
    app, record, row, models, store, choice = machine
    subject = choice.intent.subject
    match change:
        case "revoked" | "stopping":
            pending = store.withdraw(subject, "disconnect", choice.version)
            if change == "revoked":
                store.commit(pending)
        case "missing":
            store.path.unlink()
        case "slot":
            row = replace(row, connector_version="f" * 32)
        case "identity":
            record.uri += "2"
        case "user" | "issuer" | "logout":
            principal = {"user": ("issuer", "uid2", 4), "issuer": ("next", "uid", 4), "logout": None}
            app._bound_grantor = lambda _: principal[change]
        case "owner":
            record.owner = "other"
        case "main":
            record.is_main = True
        case "old":
            record.capabilities = {"custody": "external"}
        case "retained":
            from mobe.core.domain.cells.agent_templates import TEMPLATE_CAPABILITY
            record.capabilities = {TEMPLATE_CAPABILITY: "user"}
        case "device":
            app.node_id = "another"
        case "untrusted":
            app._communication_offers.resolve = lambda _: None
        case "recreated":
            record.entity_token = "new"
        case "member":
            row = replace(row, member="other")
        case "teardown":
            app.agents.find_destroy_plan = lambda _: object()
    assert not models.matches(app, record, row)
    with pytest.raises(DaemonRequestError):
        admission.pin(app, row)
    with pytest.raises(DaemonRequestError):
        facts.launch_row(app, record, record.uri, row)


def test_no_document_can_make_an_execution_member_a_connector():
    document = StructureMember("alice", "harness", kind="external")
    local = LocalMemberLaunchFacts("agent", "alice", harness="codex", cwd="/work",
                                   command=("/bin/true",), headless=False)
    spec, reason = resolve_member_desired_spec("agent", document, local)
    assert not spec and reason
    spec, reason = resolve_member_desired_spec("agent", document, replace(local, harness="external"))
    assert not spec and reason
