"""Exercise the public IPC boundaries rather than accepting a fixture-supplied identity."""

from base64 import b64decode, b64encode
from hashlib import sha256
import json

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.runtime.harness.external.protocol import wire_bytes
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from ..operator.rig import supervised as supervised
from ..operator.support import confirmation, operator as operator, proposal
from ..operator.test_switch import release
from .test_admission import issuer as issuer, statement


INSTALL = "agent.connector.installation"
ASSIGNMENT = "agent.connector.assignment"


def invoke(rig, method, parameters, origin="ipc"):
    return METHOD_REGISTRY.invoke(rig.app, method, parameters, trusted_message_origin=origin)


def envelope(rig, signer, **changes):
    body = statement(rig, **changes)
    return {"statement": body, "signature": b64encode(signer.sign(wire_bytes(body))).decode()}


def unbound():
    return {"name": "foo", "operation": "original", "version": "a" * 32}


def begin(rig, issuer):
    assert invoke(rig, INSTALL, envelope(rig, issuer))["state"] == "active"
    args = {"name": "foo", "operation": "original", "host": proposal()}
    approved = invoke(rig, "agent.connector.prepare", args)
    assert approved["create"] and approved["agent"] is None
    launched = invoke(
        rig, "agent.start", {"name": "foo", "harness": "external", "connector": confirmation(rig, approved)}
    )
    assert launched["accepted"]
    return approved, {**unbound(), "version": approved["version"]}


@pytest.mark.parametrize(
    "origin", [None, "local-gui", "mobile", "member-relay", "bound-agent", "connector", "local-operator"]
)
def test_only_operator_ipc_reaches_management(operator, issuer, origin):
    for method, body in [(INSTALL, envelope(operator, issuer)), (ASSIGNMENT, unbound())]:
        with pytest.raises(DaemonRequestError) as exc:
            invoke(operator, method, body, origin)
        assert exc.value.code == "LOCAL_OPERATOR_REQUIRED"
    assert not operator.app.agents.get("foo")
    assert not (operator.app.state_dir / "external-installations.sqlite3").exists()


def test_reading_card_does_not_allocate_member_launch_or_create_storage(operator):
    with pytest.raises(DaemonRequestError) as exc:
        invoke(operator, ASSIGNMENT, unbound())
    assert exc.value.code == "CALLER_NOT_AUTHORIZED"
    assert not operator.app.agents.get("foo") and not operator.store.path.exists()
    assert not operator.launcher.launches


def test_assignment_pins_preapproval_origin_and_current_member_without_opening_channel(supervised, issuer):
    rig = supervised
    offer, query = begin(rig, issuer)
    body = json.loads(b64decode(offer["challenge"]))
    original = rig.app.agents.require("foo")
    expected = {
        "ok": True,
        "issuer": body["issuer"],
        "account": body["account"],
        "owner": body["owner"],
        "device": body["device"],
        "agent": original.uri,
        "entity": str(original.entity_token),
        "member": "foo",
        "source": body["source"],
        "host": "installation",
        "subject": "member",
        "context": "route",
        "authorization": "grant-1",
        "operation": "original",
        "version": offer["version"],
        "fingerprint": sha256(rig.signer.public_key().public_bytes_raw()).hexdigest(),
    }
    before = invoke(rig, "agent.connector.status", {"name": "foo"})
    assert before["state"] == "offline"
    for _ in range(2):
        assert invoke(rig, ASSIGNMENT, query) == expected
    assert before == invoke(rig, "agent.connector.status", {"name": "foo"})
    assert len(rig.supervisor.launches) == 1 and not rig.supervisor.removed
    for changes in [{"version": "b" * 32}, {"operation": "other"}, {"name": "another"}]:
        with pytest.raises(DaemonRequestError) as denial:
            invoke(rig, ASSIGNMENT, {**query, **changes})
        assert denial.value.code == "CALLER_NOT_AUTHORIZED"
    assert release(rig, offer["version"])["state"] == "revoked"
    with pytest.raises(DaemonRequestError) as denial:
        invoke(rig, ASSIGNMENT, query)
    assert denial.value.code == "CALLER_NOT_AUTHORIZED"


def test_expired_installation_blocks_assignment_but_not_status_and_release(supervised, issuer):
    rig = supervised
    _, query = begin(rig, issuer)
    rig.time = 200
    with pytest.raises(DaemonRequestError) as exc:
        invoke(rig, ASSIGNMENT, query)
    assert exc.value.code == "CALLER_NOT_AUTHORIZED"
    assert invoke(rig, "agent.connector.status", {"name": "foo"})["version"] == query["version"]
    assert invoke(rig, "agent.connector.release", {**query, "operation": "end"})["state"] == "revoked"


def test_expired_assignment_cannot_return_after_reopen_and_clock_rollback(supervised, issuer):
    from mobe.core.app.terminals.members import restore_member

    rig = supervised
    _, query = begin(rig, issuer)
    current = rig.app.desired_state.load()
    (row,) = current.harnesses
    rig.time = 200
    with pytest.raises(DaemonRequestError):
        invoke(rig, ASSIGNMENT, query)
    del rig.app._communication_offers
    del rig.app._communication_installations
    rig.time = 170
    with pytest.raises(DaemonRequestError) as denied:
        invoke(rig, ASSIGNMENT, query)
    assert denied.value.code == "CALLER_NOT_AUTHORIZED"
    assert not restore_member(rig.app, current, row)
    assert len(rig.supervisor.launches) == 1
    assert invoke(rig, "agent.connector.status", {"name": "foo"})["version"] == query["version"]
    assert release(rig, query["version"])["state"] == "revoked"


def test_same_home_relogin_during_assignment_denies_delivery(supervised, issuer, monkeypatch):
    rig = supervised
    _, query = begin(rig, issuer)
    resolve = rig.app._communication_offers.resolve

    def relogin(host):
        result = resolve(host)
        rig.login = (*rig.login[:2], rig.login[2] + 1)
        return result

    monkeypatch.setattr(rig.app._communication_offers, "resolve", relogin)
    with pytest.raises(DaemonRequestError) as exc:
        invoke(rig, ASSIGNMENT, query)
    assert exc.value.code == "CALLER_NOT_AUTHORIZED"


def test_server_rejects_duplicate_claim_even_if_last_value_has_a_valid_signature(operator, issuer):
    params = envelope(operator, issuer)
    line = wire_bytes({"version": 1, "id": "proof", "method": INSTALL, "params": params})
    duplicate = line.replace(b'"state":"active"', b'"state":"revoked","state":"active"')
    assert duplicate != line
    reply = operator.app._response(duplicate)
    assert reply["error"]["code"] == "INVALID_ARGUMENT"
    assert not (operator.app.state_dir / "external-installations.sqlite3").exists()


def test_no_installation_or_assignment_http_exposure(operator):
    for method, mutates, retry in [(INSTALL, True, "never"), (ASSIGNMENT, False, "safe")]:
        row = METHOD_REGISTRY.get(method).spec
        assert (row.mode, row.audience, row.http_exposed, row.http_binding) == (
            "unary",
            ("local-operator",),
            False,
            None,
        )
        assert (row.mutates, row.retry, row.confirmation) == (mutates, retry, "none")
        assert row.params_schema["additionalProperties"] is False
        assert row.result_schema["additionalProperties"] is False
        assert {error.code for error in row.errors} == {
            "INVALID_ARGUMENT",
            "LOCAL_OPERATOR_REQUIRED",
            "CALLER_NOT_AUTHORIZED",
            "SERVICE_UNAVAILABLE",
        }


def test_restore_never_starts_a_member_after_issuer_withdrawal(supervised, issuer):
    from mobe.core.app.terminals.members import restore_member

    rig = supervised
    _, query = begin(rig, issuer)
    current = rig.app.desired_state.load()
    (row,) = current.harnesses
    invoke(rig, INSTALL, envelope(rig, issuer, sequence=2, state="revoked"))
    assert not restore_member(rig.app, current, row)
    assert len(rig.supervisor.launches) == 1 and not rig.supervisor.removed
    assert release(rig, query["version"])["state"] == "revoked"


@pytest.mark.parametrize(
    "change", ["core", "launch", "ref", "digest", "actor", "entity", "token", "version", "other", "missing"]
)
def test_orphan_cleanup_is_limited_to_the_terminal_pinned_at_approval(supervised, issuer, change):
    from dataclasses import replace
    from mobe.core.app.application.actors.communications.operator.source import retired_connector, source_for

    rig = supervised
    _, query = begin(rig, issuer)
    source = source_for(rig.app, "foo", releasing=True)
    agent = source.agent
    choice = rig.store.withdraw(source.subject, "withdraw", query["version"], source=source.key, retire=True)
    target = replace(
        rig.app._lifecycle_spec(source.row),
        expected_entity_token=agent.entity_token,
        deactivate_fences=(("harness", source.token),),
        retire_observed_harness=True,
    )
    (original,) = source.live
    assert retired_connector(rig.app, agent, choice, target, (original,)) == original
    values = {"core": "core_id", "launch": "launch_id", "ref": "ref", "digest": "spec_digest"}
    rows = source.live
    if change in values:
        rows = (replace(original, **{values[change]: "alternative"}),)
    elif change == "actor":
        target = replace(target, actor="somebody-else")
    elif change == "entity":
        target = replace(target, expected_entity_token="changed")
    elif change == "token":
        target = replace(target, deactivate_fences=(("harness", "different"),))
    elif change == "version":
        target = replace(target, harness=replace(target.harness, connector_version="f" * 32))
    elif change == "other":
        rows = (original, replace(original, ref="somebody-else"))
    elif change == "missing":
        rows = ()
    with pytest.raises(DaemonRequestError) as error:
        retired_connector(rig.app, agent, choice, target, rows)
    assert error.value.code == "SERVICE_UNAVAILABLE"
    assert not rig.supervisor.removed
