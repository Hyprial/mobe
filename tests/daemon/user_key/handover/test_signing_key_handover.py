"""The daemon hands this device's public signing key to its sidecar at least once per start and login."""

from __future__ import annotations

import itertools
import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application.netendpoints import forwarding
from mobe.core.app.application.netendpoints.reconciliation import signing_keys
from mobe.core.domain.cells.kinds.user.device.store import device_record_path
from mobe.core.edge.services.forwarding import (
    ForwardingSidecarError, ForwardingSidecarSupervisor,
)
from mobe.core.edge.services.tailnet.sidecar.rpc import SidecarRpc
from mobe.identity import IdentityTransactionLock, UserKey
from mobe.kernel import atomic_json_write
from tests.support.user_keys import change_signing

UID = "12345678123442348234123456789abc"
CYCLE = 10.0


def _cycles(daemon, count, start=0.0):
    for index in range(count):
        signing_keys.handover_for(daemon.app).run(now=start + index * CYCLE)


def _handed(daemon):
    record = daemon.record()
    return [("signing-key-set", {"deviceUid": UID, "publicKey": record["public_key"]})]


def _same(daemon, before) -> bool:
    """Compare the keys by digest only: a failing assertion never prints a record."""
    return daemon.digest() == before


def _no_answer(*_args, **_kwargs):
    raise ForwardingSidecarError("no answer", code="MEMBERSHIP_SIDECAR_TIMEOUT")


def _supervised(daemon, monkeypatch, *, capable=lambda: True):
    """The real supervisor over recorded sidecars; ``sent`` holds (sidecar number, command)."""
    from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire

    from mobe.core.app.bootstrap.discovery import ForwardingEndpoints
    from mobe.core.engine.scheduler import GenerationScheduler

    sent, numbers = [], itertools.count(1)

    def controller(_env, _on_exit):
        client, number = fake_wire(monkeypatch, []), next(numbers)
        write = client._send

        def send(request):
            sent.append((number, request["op"]))
            write(request)

        def echo(match, *, deadline):
            request = written[-1]
            response = {"v": request["v"], "event": "membership-result", "requestId": request["requestId"],
                        "op": request["op"], "data": dict(request["params"])}
            assert match(response)
            return response

        written = []
        client._send = lambda request: written.append(request) or send(request)
        client._next = lambda waiter, *, deadline: echo(
            lambda candidate: candidate.get("requestId") == waiter.request_id, deadline=deadline)
        client._signing_key_capable, client._process = capable(), SimpleNamespace(pid=1000 + number)
        client.start = client.close = lambda *_a, **_k: None
        client.status = lambda *_a, **_k: ((), {})
        return client

    supervisor = ForwardingSidecarSupervisor(
        {}, event_log=lambda *_a, **_k: None, controller_factory=controller,
        scheduler=GenerationScheduler(timer_factory=lambda *_a, **_k: SimpleNamespace(start=lambda: None, cancel=lambda: None)),
        actor_host=daemon.app._actor_hosts.host_for("forwarding-supervisor"), own_io=True,
        endpoints_factory=ForwardingEndpoints, on_installed=lambda *_a, **_k: daemon.app._sidecar_installed(),
    )
    monkeypatch.setattr(daemon.app, "_forwarding_supervisor", supervisor)
    daemon.app._device_keys._rpc = SidecarRpc(get_supervisor=lambda: daemon.app._forwarding_supervisor)
    supervisor.ensure_started()
    return sent, supervisor


def test_start_restart_and_login_hand_over_once_each(daemon, monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    monkeypatch.setattr(org_registry, "discover_organizations_for_app", lambda app, before_join=None: None)
    daemon.store.ensure()
    _cycles(daemon, 3)
    assert daemon.sidecar.calls == []
    for expected, event in enumerate((
        daemon.app._sidecar_installed, daemon.app._sidecar_installed, daemon.app._discover_organizations_on_login,
    ), 1):
        event()
        _cycles(daemon, 3)
        assert daemon.sidecar.calls == _handed(daemon) * expected


def test_the_supervisor_and_the_maintenance_pass_drive_the_hand_over(daemon, monkeypatch):
    built = {}

    class Supervisor:
        def __init__(self, environ, **options):
            built.update(options)

        def ensure_started(self):
            built["on_installed"]()

        def close(self):
            pass

    monkeypatch.setattr(forwarding, "ForwardingSidecarSupervisor", Supervisor)
    monkeypatch.setattr(daemon.app, "_ensure_tailcat_machine_binding", lambda: None)
    monkeypatch.setattr(daemon.app, "_forwarding_environment", {"MOBE_TEST": "1"})
    rpc = daemon.app._device_keys._rpc
    daemon.app._start_forwarding_supervisor()
    daemon.app._device_keys._rpc = rpc
    assert daemon.sidecar.calls == []
    daemon.app._run_org_maintenance()
    assert daemon.sidecar.calls == _handed(daemon)


def test_a_failing_maintenance_step_does_not_stop_the_hand_over(daemon, monkeypatch):
    def broken():
        raise OSError("address file")

    monkeypatch.setattr(daemon.app, "_publish_org_directory_if_address_changed", broken)
    daemon.app._sidecar_installed()
    with pytest.raises(OSError):
        daemon.app._run_org_maintenance()
    assert daemon.sidecar.calls == _handed(daemon)


def test_a_held_lock_delays_the_key_without_blocking_the_callback(daemon):
    daemon.store.ensure()
    daemon.lock.acquire(0.0)
    started = time.perf_counter()
    daemon.app._sidecar_installed()
    assert time.perf_counter() - started < 0.25
    for cycle in range(9):
        started = time.perf_counter()
        _cycles(daemon, 1, cycle * CYCLE)
        assert 0.2 < time.perf_counter() - started < 1.0
    assert daemon.sidecar.calls == []
    daemon.lock.release()
    before = daemon.digest()
    _cycles(daemon, 1, 9 * CYCLE)
    assert daemon.sidecar.calls == _handed(daemon)
    assert _same(daemon, before)


def test_after_the_hand_over_a_hundred_cycles_never_touch_the_key_store(daemon, monkeypatch):
    daemon.app._sidecar_installed()
    _cycles(daemon, 1)
    assert len(daemon.sidecar.calls) == 1
    opened = []
    real_open = UserKey.Store._open
    monkeypatch.setattr(UserKey.Store, "_open", lambda self, wait: opened.append(self) or real_open(self, wait))
    _cycles(daemon, 100, CYCLE)
    assert opened == [] and len(daemon.sidecar.calls) == 1
    daemon.app._sidecar_installed()
    _cycles(daemon, 1, 101 * CYCLE)
    assert opened and len(daemon.sidecar.calls) == 2


def test_an_idle_pass_builds_nothing_and_the_first_creation_is_shared(daemon, monkeypatch):
    built, real = [], signing_keys.SigningKeyHandover.__init__
    monkeypatch.setattr(signing_keys.SigningKeyHandover, "__init__", lambda self, app: built.append(self) or real(self, app))
    start, found = threading.Barrier(8), []

    def first():
        start.wait()
        found.append(signing_keys.handover_for(daemon.app))

    workers = [threading.Thread(target=first) for _ in range(8)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert len({id(handover) for handover in found}) == 1
    built.clear()
    _cycles(daemon, 100)
    assert built == []


def test_a_retry_waits_for_the_next_cycle(daemon):
    daemon.sidecar.failure = ForwardingSidecarError("down", code="MEMBERSHIP_SIDECAR_TIMEOUT")
    daemon.app._sidecar_installed()
    for now in (0.0, 1.0, 9.9):
        signing_keys.handover_for(daemon.app).run(now=now)
    assert len(daemon.sidecar.calls) == 1
    signing_keys.handover_for(daemon.app).run(now=10.0)
    assert len(daemon.sidecar.calls) == 2


@pytest.mark.parametrize("fault", ["file", "sidecar"])
def test_an_error_is_retried_six_times_and_then_waits_for_the_next_start(daemon, monkeypatch, fault):
    attempts = []
    if fault == "file":
        def refuse(self, **_):
            attempts.append(self)
            raise OSError("disk")

        monkeypatch.setattr(UserKey.Store, "ensure_absent_only", refuse)
    else:
        daemon.sidecar.failure = ForwardingSidecarError("down", code="MEMBERSHIP_SIDECAR_TIMEOUT")
        attempts = daemon.sidecar.calls
    daemon.app._sidecar_installed()
    _cycles(daemon, 50)
    assert len(attempts) == 7
    daemon.app._sidecar_installed()
    _cycles(daemon, 50, 50 * CYCLE)
    assert len(attempts) == 14


def _state(daemon, state):
    daemon.store.ensure()
    scrub = {"private_key": None} if state == "retired" else {}
    change_signing(daemon.app.state_dir, daemon.record()["key_id"], state=state, **scrub)


@pytest.mark.parametrize("case", [
    "quarantined", "retired", "damaged", "unsupported", "no-account", "no-device", "other-owner", "old-sidecar",
])
def test_a_final_answer_stops_after_one_attempt(daemon, monkeypatch, case):
    attempts = []
    hand_over = signing_keys.hand_over
    monkeypatch.setattr(signing_keys, "hand_over", lambda app, **kw: attempts.append(app) or hand_over(app, **kw))
    settings = daemon.home / "settings.json"
    if case in ("quarantined", "retired"):
        _state(daemon, case)
    elif case == "damaged":
        daemon.store.ensure()
        daemon.path.write_text("{")
    elif case == "unsupported":
        monkeypatch.setattr(UserKey.Store, "supported", staticmethod(lambda: False))
    elif case == "no-account":
        settings.unlink()
    elif case == "no-device":
        device_record_path(daemon.home).unlink()
    elif case == "other-owner":
        atomic_json_write(settings, {**json.loads(settings.read_text()), "owner": "bob"})
    else:
        daemon.sidecar.failure = ForwardingSidecarError("old", code="PEER_UPGRADE_REQUIRED")
        daemon.store.ensure()
    before = daemon.digest()
    daemon.app._sidecar_installed()
    _cycles(daemon, 20)
    assert len(attempts) == 1 and len(daemon.sidecar.calls) == (case == "old-sidecar")
    assert _same(daemon, before)


def test_a_login_during_an_attempt_starts_a_new_one(daemon):
    handover = signing_keys.handover_for(daemon.app)
    calls = daemon.sidecar.calls
    daemon.app._sidecar_installed()

    class Racing:
        def __call__(self, op, params, *, timeout=None):
            calls.append((op, params))
            if len(calls) == 1:
                handover.request()
            return dict(params)

    daemon.app._device_keys._rpc._rpc = Racing()
    _cycles(daemon, 5)
    assert len(calls) == 2


def test_a_missing_key_is_created_without_credentials_or_the_identity_lock(daemon, monkeypatch):
    from mobe.core.app.composition.cell_delivery.owner import sign_group_entry
    from mobe.core.domain.cells.kinds.user.onboarding import service
    from mobe.core.domain.cells.kinds.user.onboarding.credentials import credential_store

    def opened(*_args, **_kwargs):
        raise AssertionError("a login credential was opened")

    monkeypatch.setattr(credential_store, "read_login_credential", opened)
    monkeypatch.setattr(service.IdentityCredentialService, "__init__", opened)
    secret = daemon.home / "secrets" / "login.json"
    secret.parent.mkdir(mode=0o700, exist_ok=True)
    secret.write_text("{}")
    watching, touched = [True], []

    def audit(event, args):
        if watching and event == "open" and str(args[0]).endswith("login.json"):
            touched.append(args[0])

    sys.addaudithook(audit)
    transaction = IdentityTransactionLock.acquire(daemon.home, timeout=1.0)
    try:
        assert not daemon.path.exists()
        started = time.perf_counter()
        daemon.app._sidecar_installed()
        _cycles(daemon, 1)
        assert time.perf_counter() - started < 5.0
        assert daemon.sidecar.calls == _handed(daemon)
        assert sign_group_entry(daemon.app, b"header")[0] == daemon.record()["public_key"]
        assert touched == []
        secret.read_text()
        assert len(touched) == 1
    finally:
        watching.clear()
        transaction.close()


def test_the_wire_refuses_the_command_without_the_capability(monkeypatch):
    from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire

    client, sent = fake_wire(monkeypatch, []), []
    write = client._send
    client._send = lambda request: sent.append(request) or write(request)
    command = ("signing-key-set", {"deviceUid": UID})
    with pytest.raises(ForwardingSidecarError) as refused:
        client.membership_request(*command)
    assert refused.value.code == "PEER_UPGRADE_REQUIRED" and sent == []
    assert client.membership_request("dm-roster", {"tailnetId": "root"}) == {"ok": True}
    client._signing_key_capable = True
    assert client.membership_request(*command) == {"ok": True}


@pytest.mark.parametrize("capable", [False, True])
def test_a_command_this_sidecar_does_not_have_keeps_the_last_health_answer(daemon, monkeypatch, capable):
    sent, supervisor = _supervised(daemon, monkeypatch, capable=lambda: capable)
    try:
        supervisor.membership_request("membership-status", {})
        healthy = dict(supervisor.last_membership_observation)
        assert healthy["sidecarPid"] == supervisor.current_pid is not None
        _cycles(daemon, 1)
        assert [op for _, op in sent] == ["membership-status"] + ["signing-key-set"] * capable
        assert supervisor.last_membership_observation == healthy
        supervisor.endpoints().controller._controller._next = _no_answer
        with pytest.raises(ForwardingSidecarError):
            supervisor.membership_request("membership-status", {})
        assert supervisor.last_membership_observation["code"] == "MEMBERSHIP_SIDECAR_TIMEOUT"
    finally:
        supervisor.close()


def test_an_invitation_check_this_sidecar_does_not_have_keeps_readiness(daemon, monkeypatch):
    """Second place of the same rule: the invitation preview is refused before sending."""
    sent, supervisor = _supervised(daemon, monkeypatch)
    rpc = daemon.app._tailnet_service._rpc
    try:
        supervisor.membership_request("membership-status", {})
        before = rpc.current_observation()
        assert daemon.app._device_keys._rpc.current_observation() == before
        assert before[0] is True and not supervisor.invite_preview_capable
        with pytest.raises(ForwardingSidecarError) as refused:
            supervisor.membership_request("invite-preview-v1", {})
        assert refused.value.code == "SERVICE_UNAVAILABLE"
        assert [op for _, op in sent] == ["membership-status"]
        assert rpc.current_observation() == before
    finally:
        supervisor.close()


@pytest.mark.parametrize("timing", ["after-success", "awaiting-answer", "before-the-request", "old-refused"])
def test_a_sidecar_restart_never_leaves_the_new_sidecar_without_the_key(daemon, monkeypatch, timing):
    """At least once: the new sidecar gets the key, possibly twice; the sidecar acts only on a changed value."""
    built = itertools.count()
    sent, supervisor = _supervised(daemon, monkeypatch, capable=lambda: timing != "old-refused" or next(built) > 0)
    restarted, detached, log = [], threading.Event(), supervisor._event_log

    def logged(level, event, **fields):
        if event == "forwarding-restart-requested":
            detached.set()
        log(level, event, **fields)

    def answer_after_detach(answer, *args, **kwargs):
        restart(wait=False)
        assert detached.wait(5.0)
        return answer(*args, **kwargs)

    supervisor._event_log = logged

    def restart(*, wait=True):
        if not restarted:
            restarted.append(threading.Thread(target=supervisor.restart, kwargs={"reason": "test"}))
            restarted[0].start()
            if wait:
                restarted[0].join(5.0)
                assert not restarted[0].is_alive()

    try:
        if timing == "after-success":
            _cycles(daemon, 1)
            restart()
        elif timing == "awaiting-answer":
            old = supervisor.endpoints().controller._controller
            answer = old._next
            old._next = lambda *a, **k: answer_after_detach(answer, *a, **k)
        else:
            service = daemon.app._device_keys
            hand = service.set_signing_key

            def racing(*args, **kwargs):
                if timing == "before-the-request":
                    restart()
                    return hand(*args, **kwargs)
                try:
                    return hand(*args, **kwargs)
                finally:
                    restart()

            monkeypatch.setattr(service, "set_signing_key", racing)
        _cycles(daemon, 1, CYCLE)
        restarted[0].join(5.0)
        assert not restarted[0].is_alive()
        _cycles(daemon, 19, 2 * CYCLE)
        keys = [number for number, op in sent if op == "signing-key-set"]
        assert restarted and 1 <= keys.count(2) <= 2 and set(keys) <= {1, 2}
        assert keys.count(1) == (timing in ("after-success", "awaiting-answer"))
        assert signing_keys.handover_for(daemon.app)._requested == signing_keys.handover_for(daemon.app)._settled
    finally:
        supervisor.close()


def test_a_stop_during_the_request_drains_and_starts_no_new_one(daemon):
    entered, release = threading.Event(), threading.Event()

    class Hanging:
        def __call__(self, op, params, *, timeout=None):
            daemon.sidecar(op, params)
            entered.set()
            assert timeout == 1.0
            release.wait(timeout)
            raise ForwardingSidecarError("closed", code="MEMBERSHIP_SIDECAR_TIMEOUT")

    daemon.app._device_keys._rpc._rpc = Hanging()
    daemon.app._sidecar_installed()
    daemon.app._submit_org_maintenance()
    assert entered.wait(10.0)
    daemon.app.stop_event.set()
    assert daemon.app._org_maintenance_cadence.close(5.0)
    _cycles(daemon, 3, 10 ** 9)
    assert len(daemon.sidecar.calls) == 1
