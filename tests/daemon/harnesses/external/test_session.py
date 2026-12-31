"""Host proofs never replace daemon launch ownership or survive a disconnect."""

from dataclasses import replace
import hashlib
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def fixture(host="desktop", execution="run-1"):
    from mobe.core.runtime.harness.external import Binding, HostRoute, Session

    key = Ed25519PrivateKey.generate()
    route = HostRoute(host, "assistant", "approved", "policy-v1")
    binding = Binding("owner", "device", "agent", "entity", "main", "v1", route, key.public_key().public_bytes_raw())
    session = Session(binding, launch="launch", epoch="epoch", execution=execution)
    return session, key


def prove(session, key, action="open", *, at=100, op="op", data=None):
    values = {} if data is None else data
    request = session.challenge(action, op, values, now=at)
    return session.verify(key.sign(request), now=at)


@pytest.mark.parametrize("name", ("desktop", "unattended-service"))
def test_same_protocol_without_chat_or_provider(name):
    session, key = fixture(name)
    assert not session.live(now=100)
    assert prove(session, key).action == "open"
    assert session.live(now=129.99)
    prove(session, key, "renew", at=129.99)
    assert session.live(now=159)
    assert not session.live(now=159.99)
    with pytest.raises(PermissionError):
        prove(session, key, "renew", at=160)
    with pytest.raises(PermissionError):
        prove(session, key, at=161)


def test_hc_liveness_and_heartbeats_are_not_host_authority():
    session, key = fixture()
    with pytest.raises(PermissionError):
        session.challenge("list", "x", {}, now=100)
    session, key = fixture()
    prove(session, key)
    request = session.challenge("renew", "op", {}, now=101)
    with pytest.raises(PermissionError):
        session.verify(Ed25519PrivateKey.generate().sign(request), now=101)
    assert not session.live(now=101)
    with pytest.raises(PermissionError):
        session.verify(key.sign(request), now=101)


@pytest.mark.parametrize("scope", ("host", "subject", "context", "authorization", "execution",
                                    "connection", "launch", "epoch", "binding", "action", "operation", "digest"))
def test_rejects_proof_from_other_target_execution_or_action(scope):
    session, key = fixture()
    prove(session, key)
    wire = session.challenge("preview", "op2", {"deliveryId": "d2"}, now=101)
    challenge = json.loads(wire)
    assert challenge[scope]
    challenge[scope] = "other"
    signature = key.sign(json.dumps(challenge, sort_keys=True, separators=(",", ":")).encode())
    with pytest.raises(PermissionError):
        session.verify(signature, now=101)
    assert not session.live(now=101)


def test_parameters_frozen_at_challenge_and_not_echoed_in_proof():
    session, key = fixture()
    prove(session, key)
    params = {"message": "external body", "to": "B"}
    request = session.challenge("send", "call-id", params, now=102)
    assert b"external body" not in request
    expected = json.dumps(params, sort_keys=True, separators=(",", ":")).encode()
    assert json.loads(request)["digest"] == hashlib.sha256(expected).hexdigest()
    params["to"] = "C"
    signed = key.sign(request)
    call = session.verify(signed, now=103)
    assert call.params == {"message": "external body", "to": "B"}
    assert call.operation == "call-id"
    with pytest.raises(PermissionError):
        session.verify(signed, now=103)


@pytest.mark.parametrize("delay", [5, 6, 31, -1])
def test_proof_lifetime_and_clock_rollback(delay):
    session, key = fixture()
    request = session.challenge("open", "id", {}, now=100)
    with pytest.raises(PermissionError):
        session.verify(key.sign(request), now=100 + delay)
    assert not session.live(now=101)


def test_no_renewal_after_expiry_even_if_challenged_before_expiry():
    session, key = fixture()
    prove(session, key)
    request = session.challenge("renew", "id", {}, now=129)
    with pytest.raises(PermissionError):
        session.verify(key.sign(request), now=130)
    assert not session.live(now=130)


def test_close_drops_inflight_proof_and_new_connection_cannot_take_it():
    session, key = fixture()
    prove(session, key)
    stale = key.sign(session.challenge("ack", "o", {"deliveryId": "d"}, now=101))
    session.close()
    with pytest.raises(PermissionError):
        session.verify(stale, now=102)
    from mobe.core.runtime.harness.external import Session

    new = Session(session.binding, launch="launch", epoch="epoch", execution="run-1")
    prove(new, key)
    new.challenge("ack", "o", {"deliveryId": "d"}, now=101)
    with pytest.raises(PermissionError):
        new.verify(stale, now=102)


def test_returned_facts_cannot_rebind_account_or_authorization():
    session, key = fixture()
    prove(session, key)
    assert session.current(session.binding, launch="launch", epoch="epoch", now=101)
    changed = replace(session.binding, entity="other")
    assert not session.current(changed, launch="launch", epoch="epoch", now=101)
    assert not session.live(now=101)


@pytest.mark.parametrize("action", ["agent.start", "message.query", "read_body", "worker.request", ""])
def test_no_unrestricted_forwarder(action):
    session, key = fixture()
    prove(session, key)
    with pytest.raises(PermissionError):
        session.challenge(action, "op", {}, now=101)


@pytest.mark.parametrize("field", ["from", "actor", "recipient", "sessionRef", "worker", "onBehalfOf",
                                    "model", "attachments", "resourcePaths", "idempotencyKey", "command"])
def test_no_caller_selected_identity_or_local_resources(field):
    session, key = fixture()
    prove(session, key)
    with pytest.raises(PermissionError):
        session.challenge("send", "op", {"message": "x", "to": "A", field: "other"}, now=101)


def test_revoke_closes_old_proofs_even_when_checks_are_observe_only():
    session, key = fixture()
    prove(session, key)
    assert prove(session, key, "close", at=101).action == "close"
    assert not session.live(now=101)
    with pytest.raises(PermissionError):
        prove(session, key, "renew", at=101)
