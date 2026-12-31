"""A current terminal, current member and route proof are independently required."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Event

import pytest

from .test_session import fixture


def start():
    from mobe.core.runtime.harness.external import Authority, PROTOCOL, REQUIRED

    model, key = fixture()
    state = [model.binding, model.launch, model.epoch]
    now = [500]
    service = Authority(current=lambda: tuple(state), clock=lambda: now[0])
    session = service.connect("run", PROTOCOL, REQUIRED)
    ticket = service.issue(session, "open", "ready", {})
    service.answer(session, key.sign(ticket))
    assert service.online()
    return service, session, state, key, now


def test_unknown_host_features_and_terminal_are_rejected_before_exposure():
    from mobe.core.runtime.harness.external import Authority, PROTOCOL, REQUIRED

    model, _ = fixture()
    gate = Authority(current=lambda: None)
    with pytest.raises(PermissionError):
        gate.connect("execution", PROTOCOL, REQUIRED)
    gate = Authority(current=lambda: (model.binding, model.launch, model.epoch))
    for capability in REQUIRED:
        with pytest.raises(PermissionError):
            gate.connect("execution", PROTOCOL, REQUIRED - {capability})
    with pytest.raises(PermissionError):
        gate.connect("execution", "v0", REQUIRED)
    assert not gate.online()


@pytest.mark.parametrize("changed", ("owner", "device", "agent", "entity", "member", "version",
                                      "authorization", "launch", "epoch"))
def test_rebind_while_proving_denies_the_write(changed):
    gate, session, state, key, _ = start()
    ticket = gate.issue(session, "reply", "op", {"deliveryId": "d", "message": "answer"})
    if changed in {"launch", "epoch"}:
        state[{"launch": 1, "epoch": 2}[changed]] = "different"
    elif changed == "authorization":
        state[0] = replace(state[0], route=replace(state[0].route, authorization="changed"))
    else:
        state[0] = replace(state[0], **{changed: "different"})
    with pytest.raises(PermissionError):
        gate.answer(session, key.sign(ticket))
    assert not gate.online()


@pytest.mark.parametrize("action", ["list", "preview", "result"])
def test_disconnect_suppresses_returned_data_without_waiting_for_lookup(action):
    gate, session, _, key, _ = start()
    params = {"list": {}, "preview": {"deliveryId": "d"}, "result": {"operation": "op"}}[action]
    ticket = gate.issue(session, action, "query", params)
    entered = Event()
    finish = Event()

    def read(call):
        entered.set()
        assert finish.wait(5)
        return {"message": "not for a stale connection"}

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = pool.submit(gate.answer, session, key.sign(ticket), read)
        try:
            assert entered.wait(3)
            pool.submit(gate.disconnect, session).result(timeout=2)
        finally:
            finish.set()
        with pytest.raises(PermissionError):
            result.result()
    assert not gate.online()


def test_silent_timeout_without_traffic_and_stale_close_do_not_kill_successor():
    from mobe.core.runtime.harness.external import PROTOCOL, REQUIRED

    gate, old, _, key, now = start()
    with pytest.raises(PermissionError):
        gate.connect("other", PROTOCOL, REQUIRED)
    assert gate.online()
    now[0] += 30
    assert not gate.online()
    new = gate.connect("next", PROTOCOL, REQUIRED)
    challenge = gate.issue(new, "open", "connect", {})
    gate.answer(new, key.sign(challenge))
    gate.disconnect(old)
    with pytest.raises(PermissionError):
        gate.issue(old, "close", "close", {})
    assert gate.online()
    gate.revoke()
    assert not gate.online()
    with pytest.raises(PermissionError):
        gate.connect("next", PROTOCOL, REQUIRED)


def test_at_most_one_proved_call_while_two_workers_compete():
    gate, session, _, key, _ = start()
    ticket = gate.issue(session, "ack", "op", {"deliveryId": "d"})
    proof = key.sign(ticket)
    done = []
    go = Barrier(4)

    def run():
        go.wait(5)
        try:
            gate.answer(session, proof, lambda call: done.append(call.operation))
        except PermissionError:
            pass

    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(run) for _ in range(4)]
        for job in jobs:
            job.result(timeout=5)
    assert done == ["op"]


def test_delayed_proof_cannot_reuse_a_cancelled_connection():
    gate, session, _, key, _ = start()
    ticket = gate.issue(session, "ack", "id", {"deliveryId": "d"})
    gate.disconnect(session)
    seen = []
    with pytest.raises(PermissionError):
        gate.answer(session, key.sign(ticket), seen.append)
    assert not seen


def test_no_parameters_in_logs_and_fresh_challenge_required_for_heartbeat():
    gate, session, _, key, now = start()
    now[0] += 10
    ticket = gate.issue(session, "send", "op", {"to": "person", "message": "sensitive text"})
    result = gate.answer(session, key.sign(ticket), repr)
    assert "sensitive text" not in result
    now[0] += 20
    assert not gate.online()


def test_online_stays_false_before_proof_and_status_never_calls_the_host():
    from mobe.core.runtime.harness.external import Authority, PROTOCOL, REQUIRED

    model, key = fixture()
    probes = []

    def context():
        probes.append(True)
        return model.binding, model.launch, model.epoch

    gate = Authority(current=context)
    session = gate.connect("exec", PROTOCOL, REQUIRED)
    assert not gate.online()
    ticket = gate.issue(session, "open", "connect", {})
    assert not gate.online()
    assert gate.answer(session, key.sign(ticket)) == {"connected": True, "leaseSeconds": 30, "renewSeconds": 10}
    count = len(probes)
    assert gate.online()
    assert len(probes) == count


def test_completed_read_is_suppressed_after_lease_expiry():
    gate, session, _, key, now = start()
    ticket = gate.issue(session, "list", "op", {})

    def slow(call):
        now[0] += 30
        return {"messages": ["secret"]}

    with pytest.raises(PermissionError):
        gate.answer(session, key.sign(ticket), slow)
    assert not gate.online()


def test_two_simultaneous_challenges_do_not_overwrite_one_another():
    gate, session, _, key, _ = start()
    ticket = gate.issue(session, "send", "send", {"to": "a", "message": "one"})
    with pytest.raises(PermissionError):
        gate.issue(session, "send", "send", {"to": "b", "message": "two"})
    with pytest.raises(PermissionError):
        gate.answer(session, key.sign(ticket), lambda call: pytest.fail("unexpected delivery"))
    assert not gate.online()


@pytest.mark.parametrize("status,receipt", [("unknown", "some"), ("accepted", ""), ("pending", "x")])
def test_only_unambiguous_acceptance_evidence_can_be_proved(status, receipt):
    gate, session, _, _, _ = start()
    params = {"deliveryId": "d", "status": status}
    if receipt:
        params["receipt"] = receipt
    with pytest.raises(PermissionError):
        gate.issue(session, "acceptance", "op", params)
