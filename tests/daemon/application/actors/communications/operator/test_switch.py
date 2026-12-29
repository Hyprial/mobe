"""Transfer only a selected operator's member, with verified stop receipts."""

from contextlib import contextmanager
from dataclasses import replace

import pytest

from mobe.kernel import DaemonRequestError, connect_local_ipc, ipc_errors
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.harnesses.external.link.test_wire import Host, wait_for
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from .rig import external, supervised as supervised, status
from .support import confirmation, prepare, operator as operator


def release(rig, version, op="withdraw"):
    from mobe.core.app.application.actors.communications.operator import release_connection

    return release_connection(rig.app, {"name": "foo", "version": version, "operation": op})


def switch(rig, version, operation="switch"):
    offer = prepare(rig, operation=operation, version=version, context="replacement", authorization="next")
    return {"name": "foo", "harness": "external", "mode": "interactive",
            "connector": confirmation(rig, offer)}


def resume(rig, version):
    return rig.app.start_agent({"name": "foo", "harness": "external", "mode": "interactive",
                                "connector": {"resume": True, "version": version}})


def start(rig):
    request = external(rig)
    rig.app.start_agent(request)
    return request["connector"]["version"]


@contextmanager
def connected(rig):
    agent = rig.app.agents.require("foo")
    process = rig.app._member_terminal_connector.communication(agent.uri)
    wait_for(lambda: process._listening or (process.bind_if_confirmed() or process._listening))
    with connect_local_ipc(process.relay.path, 3) as stream:
        assert (host := Host(stream, rig.signer)).ask("open")["result"]["connected"]
        yield process, host


def test_recovered_connector_is_retired_only_by_its_lifecycle(supervised, monkeypatch):
    rig = supervised
    app = rig.app
    version = start(rig)
    uri = app.agents.require("foo").uri
    app._release_agent_binding(uri)
    app._seed_agent_bindings()
    assert app._agent_liveness.binding(uri).operation_id is None
    original, = rig.supervisor.rows

    def interrupt(*args, **kwargs):
        raise DaemonRequestError("SERVICE_UNAVAILABLE", "Before lifecycle admission")

    with monkeypatch.context() as patch:
        patch.setattr(app, "_run_lifecycle_operation", interrupt)
        with pytest.raises(DaemonRequestError):
            release(rig, version)
    assert status(rig)["state"] == "stopping"
    assert not rig.supervisor.removed and rig.supervisor.rows == (original,)
    result = release(rig, version)
    assert result["state"] == "revoked" and release(rig, version) == result
    assert rig.supervisor.removed == [original] and not rig.supervisor.rows
    assert not app.desired_state.load().harnesses


def test_explicit_disconnect_keeps_the_binding_but_revocation_does_not(supervised):
    rig = supervised
    version = start(rig)
    agent = rig.app.agents.require("foo")
    with connected(rig) as (old, _):
        assert rig.app.handle("agent.stop", {"name": "foo"})["ok"]
        assert not old.reachable()
    assert status(rig)["state"] == "stopped"
    assert resume(rig, version)["accepted"]
    with connected(rig) as (active, _):
        receipt = release(rig, version)
        assert receipt["state"] == "revoked" and not active.reachable()
        assert receipt == release(rig, version)
        assert "endpoint" not in receipt
    assert rig.app.agents.require("foo").uri == agent.uri
    assert not rig.supervisor.rows
    assert not rig.app.desired_state.load().harnesses
    with pytest.raises(DaemonRequestError):
        resume(rig, version)


def test_replace_host_invalidates_the_old_connection_before_stop_and_launch(supervised, monkeypatch):
    rig = supervised
    previous = start(rig)
    agent = rig.app.agents.require("foo")
    with connected(rig) as (old, _):
        request = switch(rig, previous)
        assert old.reachable()
        check = rig.supervisor.stop_member_terminal
        seen = []

        def stop(row, **kwargs):
            seen.append((old.reachable(), status(rig)["state"], len(rig.supervisor.launches)))
            return check(row, **kwargs)

        with monkeypatch.context() as m:
            m.setattr(rig.supervisor, "stop_member_terminal", stop)
            assert rig.app.start_agent(request)["accepted"]
        assert seen == [(False, "stopping", 1)]
        assert not old.reachable() and len(rig.supervisor.rows) == 1
    assert status(rig, operation="connect")["state"] == "superseded"
    with connected(rig) as (new, host):
        assert new.observed.launch_id != old.observed.launch_id
        assert rig.app.agents.require("foo").entity_token == agent.entity_token
        assert new.session_ref != old.session_ref
        assert host.challenges[-1]["context"] == "replacement"
        with pytest.raises(DaemonRequestError):
            release(rig, previous)
        assert new.reachable()


@pytest.mark.parametrize("valid_checks", [0, 1], ids=["after-stop", "before-launch"])
@pytest.mark.parametrize("failure", ["revoked", "rotated", "unreadable"])
def test_lost_installation_after_stop_requires_fresh_operator_choice(supervised, monkeypatch, failure, valid_checks):
    from mobe.core.app.application.actors.communications import Offers

    rig = supervised
    app = rig.app
    original = start(rig)
    member = app.agents.require("foo")
    request = switch(rig, original)
    failed = request["connector"]["version"]
    stop = rig.supervisor.stop_member_terminal
    checks = []

    def invalid(host):
        checks.append(host)
        if len(checks) <= valid_checks:
            return rig.signer.public_key().public_bytes_raw()
        if failure == "unreadable":
            raise OSError("installation unavailable")
        return bytes(32) if failure == "rotated" else None

    def retire(row, **kwargs):
        stop(row, **kwargs)
        app._communication_offers = Offers(invalid)

    with connected(rig) as (old, _):
        with monkeypatch.context() as patch:
            patch.setattr(rig.supervisor, "stop_member_terminal", retire)
            with pytest.raises(DaemonRequestError):
                app.start_agent(request)
        assert not old.reachable()
    assert checks == ["installation"] * (valid_checks + 1)
    assert not rig.supervisor.rows and not app.desired_state.load().harnesses
    assert len(rig.supervisor.removed) == len(rig.supervisor.launches) == 1
    assert status(rig) == {"ok": True, "operation": "switch", "version": failed, "state": "needs-recovery"}
    app._communication_offers = Offers(
        lambda host: rig.signer.public_key().public_bytes_raw() if host in {"installation", "replacement"} else None,
    )
    for version in (original, failed):
        with pytest.raises(DaemonRequestError):
            resume(rig, version)
    with pytest.raises(DaemonRequestError):
        app.start_agent(request)
    with pytest.raises(DaemonRequestError):
        prepare(rig, version=original, operation="stale", host="replacement")
    fresh = prepare(rig, version=failed, operation="recover", host="replacement")
    assert not rig.supervisor.rows
    assert app.start_agent({**request, "connector": confirmation(rig, fresh)})["accepted"]
    assert status(rig, operation="switch")["state"] == "superseded"
    assert status(rig)["version"] == fresh["version"]
    assert app.agents.require("foo").uri == member.uri
    assert len(rig.supervisor.removed) == 1 and len(rig.supervisor.launches) == 2
    with connected(rig) as (current, _):
        assert current.reachable() and not old.reachable()


@pytest.mark.parametrize("late", [False, True])
def test_no_second_start_on_unconfirmed_stop_then_look_up_the_original_operation(supervised, monkeypatch, late):
    rig = supervised
    previous = start(rig)
    request = switch(rig, previous)
    actual = rig.app._run_lifecycle_operation
    operations = []

    def interrupt(operation, *args, **kwargs):
        operations.append(operation.operation_id)
        if late:
            actual(operation, *args, **kwargs)
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Receipt not delivered")

    with connected(rig) as (old, _):
        with monkeypatch.context() as m:
            m.setattr(rig.app, "_run_lifecycle_operation", interrupt)
            with pytest.raises(DaemonRequestError):
                rig.app.start_agent(request)
        assert status(rig)["state"] == "stopping" and not old.reachable()
        assert len(rig.supervisor.launches) == 1
        assert len(operations) == 1
    with pytest.raises(DaemonRequestError):
        prepare(rig, operation="escape", version=request["connector"]["version"])
    with pytest.raises(DaemonRequestError):
        resume(rig, previous)
    assert resume(rig, request["connector"]["version"])["accepted"]
    assert len(rig.supervisor.launches) == 2 and len(rig.supervisor.removed) == 1
    assert rig.app._lifecycle_manager.result(operations[0]).state == "completed"
    assert status(rig)["version"] == request["connector"]["version"]


def test_changed_terminal_cancels_consent_without_killing_the_stranger(supervised):
    rig = supervised
    previous = start(rig)
    request = switch(rig, previous)
    observed, = rig.supervisor.rows
    rig.supervisor.rows = (replace(observed, launch_id="other"),)
    try:
        with pytest.raises(DaemonRequestError):
            rig.app.start_agent(request)
        assert not rig.supervisor.removed
        assert status(rig)["version"] == previous
    finally:
        rig.supervisor.rows = (observed,)


def test_malformed_delivery_during_the_swap_is_not_silently_ignored(supervised):
    rig = supervised
    previous = start(rig)
    request = switch(rig, previous)
    rig.app._inbox.member_deliveries = lambda *a, **kw: [{"seq": 7, "state": "broken", "messageIds": ["d2"]}]
    with pytest.raises(DaemonRequestError):
        rig.app.start_agent(request)
    assert not rig.supervisor.removed and len(rig.supervisor.launches) == 1
    assert status(rig)["state"] == "stopping"
    rig.app._inbox.member_deliveries = lambda *a, **kw: []
    assert resume(rig, request["connector"]["version"])["accepted"]


def test_stopped_external_member_cannot_be_claimed_by_an_implicit_native_start(supervised):
    rig = supervised
    start(rig)
    rig.app.lifecycle_down({"target": "foo"})
    params = {"name": "foo", "mode": "interactive", "harness": "claude"}
    with pytest.raises(DaemonRequestError):
        rig.app.start_agent(params)
    with pytest.raises(DaemonRequestError):
        rig.app._ipc_lifecycle_start("lifecycle.start", {"name": "foo", "provider": "claude", "headless": False})
    assert not rig.launcher.launches


@pytest.mark.parametrize("stopped,stage", [
    (False, "before-hc"), (False, "hc-receipt"),
    (True, "before-launch"), (True, "before-hc"), (True, "hc-receipt"),
])
@pytest.mark.parametrize("loss", ["revoked", "rotated", "unreadable"])
def test_installation_lost_in_launch_does_not_reactivate_on_return(supervised, monkeypatch, stage, stopped, loss):
    rig = supervised
    request = external(rig)
    version = request["connector"]["version"]
    if stopped:
        assert rig.app.start_agent(request)["accepted"]
        assert rig.app.handle("agent.stop", {"name": "foo"})["ok"]
        assert status(rig)["state"] == "stopped"
        request = {**request, "connector": {"resume": True, "version": version}}
    launches = len(rig.supervisor.launches)
    start_program = rig.launcher.start
    terminal = rig.supervisor.ensure_running_and_run_terminal
    checks = []

    def missing(host):
        checks.append(host)
        if loss == "unreadable":
            raise OSError("installation unavailable")
        return bytes(32) if loss == "rotated" else None

    def start_without_installation(spec):
        patch.setattr(rig.app._communication_offers, "resolve", missing)
        return start_program(spec)

    def lose_before_acceptance(*args, **kwargs):
        result = terminal(*args, **kwargs)
        patch.setattr(rig.app._communication_offers, "resolve", missing)
        return result

    with monkeypatch.context() as patch:
        if stage == "before-launch":
            patch.setattr(rig.app._communication_offers, "resolve", missing)
        elif stage == "hc-receipt":
            patch.setattr(rig.supervisor, "ensure_running_and_run_terminal", lose_before_acceptance)
        else:
            patch.setattr(rig.launcher, "start", start_without_installation)
        with pytest.raises(DaemonRequestError):
            rig.app.start_agent(request)
    assert checks and not rig.supervisor.rows
    assert len(rig.supervisor.launches) == launches + int(stage == "hc-receipt")
    failed = status(rig)
    with pytest.raises(DaemonRequestError):
        resume(rig, version)
    assert failed["state"] == "needs-recovery" and "endpoint" not in failed
    assert failed["version"] == version
    assert status(rig) == failed and not rig.supervisor.rows
    assert release(rig, version)["state"] == "revoked"


def test_previously_started_version_can_resume_after_an_ordinary_launch_failure(supervised, monkeypatch):
    rig = supervised
    version = start(rig)
    assert rig.app.handle("agent.stop", {"name": "foo"})["ok"]

    def unavailable(*args, **kwargs):
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "No hc")

    with monkeypatch.context() as patch:
        patch.setattr(rig.app, "_run_lifecycle_operation", unavailable)
        with pytest.raises(DaemonRequestError):
            resume(rig, version)
    assert not rig.supervisor.rows
    assert resume(rig, version)["accepted"]
    with connected(rig) as (active, _):
        assert active.reachable() and status(rig)["version"] == version


def test_launch_failure_after_upgrade_never_restores_former_custody(supervised, monkeypatch):
    rig = supervised
    app = rig.app
    agent = app.agents.create("foo", capabilities={"custody": "external", "attached": True})
    request = external(rig, oldStopped=True)

    def refuse(*args, **kwargs):
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "No hc")

    with monkeypatch.context() as m:
        m.setattr(app, "_run_lifecycle_operation", refuse)
        with pytest.raises(DaemonRequestError):
            app.start_agent(request)
    upgraded = app.agents.require("foo")
    assert upgraded.uri == agent.uri and upgraded.capabilities["custody"] == "daemon"
    assert status(rig)["state"] == "needs-recovery"
    assert not app.start_agent(request)["running"] and not rig.supervisor.launches
    assert resume(rig, request["connector"]["version"])["accepted"]
    assert len(rig.supervisor.launches) == 1
