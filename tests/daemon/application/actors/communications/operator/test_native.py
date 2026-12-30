"""Hand back to a configured native member without exposing or clearing its model."""

from dataclasses import replace
from types import SimpleNamespace
import shutil

import pytest

from mobe.core.app.composition.cells.agents import attach_agent_cells
from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.application.actors.model_configuration.test_gateway import Provider
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from .rig import supervised as supervised, status
from .support import operator as operator
from .test_switch import connected, release, resume, start, switch


@pytest.fixture
def configured(supervised, monkeypatch, tmp_path):
    rig = supervised
    app = rig.app
    fs, _ = org_fs(f"user:{app.owner}")
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=fs))
    app._cell_runtime, _ = runtime(tmp_path, fs)
    registrar = attach_agent_cells(app, app._cell_runtime)
    app._agent_cell_registrar = registrar
    app._agent_cells_detach = registrar.detach
    app.model_provider = Provider()
    app.handle("agent.create", {"name": "foo", "harness": "claude"})
    revision = binding(app)["cell"]["revision"]
    app.handle("agent.model.configure", {
        "name": "foo", "operationId": "select-native", "expectedBindingRevision": 0,
        "expectedCellRevision": revision,
        "configuration": {"harness": "claude", "mode": "interactive", "model": "group/work"},
    }, _trusted_message_origin="ipc")
    return rig


def binding(app):
    return app.handle("agent.model.status", {"name": "foo"}, _trusted_message_origin="ipc")


def takeover(version):
    return {"name": "foo", "mode": "interactive", "harness": "claude", "model": "group/work",
            "connector": {"replace": True, "operation": "native", "version": version, "bindingRevision": 1}}


def test_external_start_keeps_the_model_without_loading_it_and_native_rechecks_it(configured):
    rig = configured
    app = rig.app
    previous = binding(app)
    agent = app.agents.require("foo")
    app.model_provider.models = ()
    before = app.model_provider.lookups
    version = start(rig)
    assert app.model_provider.lookups == before
    assert binding(app)["binding"] == previous["binding"]
    with connected(rig) as (old, _):
        with pytest.raises(DaemonRequestError):
            app.start_agent(takeover(version))
        assert app.model_provider.lookups > before
        assert old.reachable() and status(rig)["state"] == "online"
        assert not rig.supervisor.removed and not rig.launcher.launches
        app.model_provider.models = ("group/work",)
        assert app.start_agent(takeover(version))["ok"]
        assert not old.reachable()
    assert len(rig.supervisor.removed) == 1 and not rig.supervisor.rows
    assert status(rig)["state"] == "native"
    assert binding(app)["binding"] == previous["binding"]
    assert app.agents.require("foo").uri == agent.uri
    desired, = app.desired_state.load().harnesses
    assert desired.harness == "claude" and desired.model == "group/work"
    assert desired.connector_version is None
    assert len(rig.launcher.launches) == 1
    assert app.start_agent(takeover(version))["ok"]
    assert len(rig.launcher.launches) == 1


@pytest.mark.parametrize("change", ["binary", "model", "gone", "version", "revision", "no-choice", "host"])
def test_bad_native_target_preserves_the_current_host(configured, monkeypatch, change):
    rig = configured
    app = rig.app
    version = start(rig)
    request = takeover(version)
    match change:
        case "binary":
            monkeypatch.setattr(shutil, "which", lambda *a, **kw: None)
        case "model":
            request["model"] = "group/other"
        case "gone":
            app.model_provider.models = ("group/other",)
        case "version":
            request["connector"]["version"] = "x"
        case "revision":
            request["connector"]["bindingRevision"] = 2
        case "no-choice":
            request.pop("connector")
        case "host":
            request["harness"] = "codex"
    with connected(rig) as (old, _):
        with pytest.raises(DaemonRequestError):
            app.start_agent(request)
        assert old.reachable() and status(rig)["state"] == "online"
        assert not rig.supervisor.removed and not rig.launcher.launches


def test_running_native_member_is_stopped_before_first_commission(configured):
    rig = configured
    app = rig.app
    native = takeover(None)
    native.pop("connector")
    assert app.start_agent(native)["ok"]
    agent = app.agents.require("foo")
    assert rig.launcher.launches[-1][-1].running
    request = switch(rig, None)
    assert app.start_agent(request)["accepted"]
    assert not rig.launcher.launches[-1][-1].running
    assert len(rig.supervisor.rows) == 1 and app.agents.require("foo").uri == agent.uri


@pytest.mark.parametrize("destination", ["native", "release"])
def test_only_the_current_failed_choice_can_be_released_or_replaced(configured, monkeypatch, destination):
    from mobe.core.app.application.actors.communications import Offers

    rig = configured
    app = rig.app
    previous = start(rig)
    request = switch(rig, previous)
    failed = request["connector"]["version"]
    stop = rig.supervisor.stop_member_terminal

    def retire(row, **kwargs):
        stop(row, **kwargs)
        app._communication_offers = Offers(lambda _: None)

    with monkeypatch.context() as patch:
        patch.setattr(rig.supervisor, "stop_member_terminal", retire)
        with pytest.raises(DaemonRequestError):
            app.start_agent(request)
    assert status(rig)["state"] == "needs-recovery"
    with pytest.raises(DaemonRequestError):
        authorize(app, app.agents.require("foo").uri, "before-stop")
    with pytest.raises(DaemonRequestError):
        app.start_agent(takeover(previous))
    with pytest.raises(DaemonRequestError):
        release(rig, previous)
    if destination == "native":
        assert app.start_agent(takeover(failed))["accepted"]
        assert status(rig)["state"] == "native"
    else:
        assert release(rig, failed)["state"] == "revoked"
    assert status(rig, operation="switch")["state"] == "superseded"
    with pytest.raises(DaemonRequestError):
        resume(rig, failed)
    assert len(rig.supervisor.launches) == 1


@pytest.fixture
def retained(configured, monkeypatch):
    app = configured.app
    monkeypatch.setattr(app._harnesses.actor, "_automatic_restore_allowed",
                        app._member_terminal_connector.automatic_restore_allowed)
    return configured


def ended_member(rig):
    from mobe.core.app.terminals.members import launch_resource_token
    from tests.daemon.harnesses.external.link.test_wire import wait_for

    app = rig.app
    version = start(rig)
    with connected(rig) as (member, _):
        row, = app.desired_state.load().harnesses
        assert row.connector_version == version and row.status == "running"
        terminal, = rig.supervisor.rows
        rig.supervisor.rows = (replace(terminal, evidence=TerminalEvidence.PROGRAM_ENDED),)

        def ended():
            app._harnesses.reconcile()
            return app.desired_state.load().harnesses == (replace(row, status="stopped"),)

        wait_for(ended)
        assert not member.running
    stopped = replace(row, status="stopped")
    state = app.desired_state.load()
    assert state.harnesses == (stopped,) and not rig.supervisor.rows
    assert status(rig)["state"] == "stopped"
    return stopped, launch_resource_token(state, stopped)


def confirmed_end(rig):
    row, token = ended_member(rig)
    assert token and rig.app.desired_state.confirm_terminal_end(token)
    return row


def assert_stopped_resource(app, row):
    state = app.desired_state.load()
    assert state.harnesses == (row,)
    assert not any(r.domain == "harness" and not r.completed for r in state.lifecycle_receipts)
    resource, = [r for r in state.lifecycle_resources if r.resource_key == "harness:external:foo"]
    assert resource.active and resource.payload == row.to_json()


@pytest.mark.parametrize("failure", ["launch", "managed-route"])
def test_retained_stop_after_launch_or_route_failure_can_retry(retained, monkeypatch, failure):
    from mobe.core.app.lifecycle_manager.vocabulary import LifecycleStepFailed

    rig = retained
    app = rig.app
    row = confirmed_end(rig)
    version = row.connector_version
    manager = app._lifecycle_manager._effects_engine
    perform = manager._perform
    observed = []

    def fail_launch(spec):
        observed.append("launch")
        raise RuntimeError("communication program failed")

    def fail_route(operation_id, ordinal, step, direction):
        if step.name == "route.managed.ensure" and direction == "forward":
            observed.append("managed-route")
            raise LifecycleStepFailed("managed route failed")
        return perform(operation_id, ordinal, step, direction)

    with monkeypatch.context() as patch:
        if failure == "launch":
            patch.setattr(rig.launcher, "start", fail_launch)
        else:
            patch.setattr(manager, "_perform", fail_route)
        with pytest.raises(DaemonRequestError):
            resume(rig, version)
    assert observed and set(observed) == {failure}
    assert not rig.supervisor.rows
    assert len(rig.supervisor.launches) == 1 + int(failure == "managed-route")
    assert_stopped_resource(app, row)
    assert resume(rig, version)["accepted"]
    with connected(rig) as (active, _):
        assert active.reachable() and status(rig)["version"] == version


def expired_stop(rig, monkeypatch, stage="entry"):
    row = confirmed_end(rig)
    start_program = rig.launcher.start
    terminal = rig.supervisor.ensure_running_and_run_terminal
    checks = []

    def missing(host):
        checks.append(host)
        return None

    def unavailable(spec):
        patch.setattr(rig.app._communication_offers, "resolve", missing)
        return start_program(spec)

    def withdrawn(*args, **kwargs):
        result = terminal(*args, **kwargs)
        patch.setattr(rig.app._communication_offers, "resolve", missing)
        return result

    with monkeypatch.context() as patch:
        if stage == "entry":
            patch.setattr(rig.app._communication_offers, "resolve", missing)
        elif stage == "before-hc":
            patch.setattr(rig.launcher, "start", unavailable)
        else:
            patch.setattr(rig.supervisor, "ensure_running_and_run_terminal", withdrawn)
        with pytest.raises(DaemonRequestError):
            resume(rig, row.connector_version)
    assert checks and not rig.supervisor.rows
    assert len(rig.supervisor.launches) == 1 + int(stage == "hc-receipt")
    assert_stopped_resource(rig.app, row)
    failed = status(rig)
    assert failed["state"] == "needs-recovery" and failed["version"] == row.connector_version
    with pytest.raises(DaemonRequestError):
        resume(rig, row.connector_version)
    assert status(rig) == failed
    return row


@pytest.mark.parametrize("stage", ["entry", "before-hc", "hc-receipt"])
@pytest.mark.parametrize("target", ["new-approval", "release", "native"])
def test_retained_external_stop_after_failed_resume_accepts_a_new_decision(retained, monkeypatch, target, stage):
    rig = retained
    app = rig.app
    identity = app.agents.require("foo").uri
    model = binding(app)["binding"]
    stopped = expired_stop(rig, monkeypatch, stage)
    version = stopped.connector_version
    if target == "new-approval":
        request = switch(rig, version)
        assert app.start_agent(request)["accepted"]
        with connected(rig) as (replacement, _):
            assert replacement.reachable()
            assert status(rig)["version"] == request["connector"]["version"] != version
        assert len(rig.supervisor.launches) == 2 + int(stage == "hc-receipt")
    elif target == "release":
        assert release(rig, version)["state"] == "revoked"
        assert not app.desired_state.load().harnesses and not rig.supervisor.rows
    else:
        assert app.start_agent(takeover(version))["accepted"]
        assert status(rig)["state"] == "native"
        native, = app.desired_state.load().harnesses
        assert native.harness == "claude" and native.connector_version is None
    assert stopped not in app.desired_state.load().harnesses
    assert status(rig, operation="connect")["state"] == "superseded"
    with pytest.raises(DaemonRequestError):
        resume(rig, version)
    assert app.agents.require("foo").uri == identity
    assert binding(app)["binding"] == model
    assert len(rig.supervisor.removed) == 1 + int(stage == "hc-receipt")


def test_retained_stop_requires_final_confirmation_before_changing_members(retained):
    rig = retained
    row, token = ended_member(rig)
    version = row.connector_version
    for action in (lambda: switch(rig, version), lambda: release(rig, version),
                   lambda: rig.app.start_agent(takeover(version)), lambda: resume(rig, version)):
        with pytest.raises(DaemonRequestError):
            action()
        assert status(rig)["state"] == "stopped"
        assert rig.app.desired_state.load().harnesses == (row,)
    assert rig.app.desired_state.confirm_terminal_end(token)
    assert resume(rig, version)["accepted"]
    with connected(rig) as (active, _):
        assert active.reachable() and status(rig)["version"] == version


@pytest.mark.parametrize("change", ["version", "owner", "pending", "live", "unknown", "running", "no-token"])
def test_retained_stop_recovery_is_fenced_by_the_original_record(retained, monkeypatch, change):
    rig = retained
    app = rig.app
    row = expired_stop(rig, monkeypatch)
    version = row.connector_version
    state = app.desired_state.load()
    prior = rig.supervisor.removed[0]
    snapshot = state
    if change in {"live", "unknown"}:
        evidence = TerminalEvidence.LIVE if change == "live" else TerminalEvidence.UNKNOWN
        rig.supervisor.rows = (replace(prior, evidence=evidence),)
    elif change == "pending":
        resource = next(r for r in state.lifecycle_resources if r.domain == "harness")
        pending = SimpleNamespace(domain="harness", resource_key=resource.resource_key, completed=False)
        snapshot = replace(state, lifecycle_receipts=(*state.lifecycle_receipts, pending))
    elif change == "no-token":
        snapshot = replace(state, lifecycle_resources=())
    else:
        options = {"version": {"connector_version": "0" * 32}, "owner": {"pinned_owner": "other"},
                   "running": {"status": "running"}}
        altered = replace(row, **options[change])
        resources = tuple(replace(r, payload=altered.to_json()) if r.domain == "harness" else r
                          for r in state.lifecycle_resources)
        snapshot = replace(state, harnesses=(altered,), lifecycle_resources=resources)
    with monkeypatch.context() as patch:
        patch.setattr(app.desired_state, "load", lambda: snapshot)
        with pytest.raises(DaemonRequestError):
            switch(rig, version)
        with pytest.raises(DaemonRequestError):
            release(rig, version)
        with pytest.raises(DaemonRequestError):
            app.start_agent(takeover(version))
    assert status(rig)["state"] == "needs-recovery"
    assert app.desired_state.load().harnesses == (row,)
    assert len(rig.supervisor.removed) == len(rig.supervisor.launches) == 1


def authorize(app, actor, delivery):
    return app.handle("message.member_delivery.retry", {
        "recipient": actor, "member": "foo", "deliveryId": delivery,
        "expectedAttempt": 1, "acceptPossibleDuplicate": True,
    }, _trusted_message_origin="ipc")


def test_round_trip_forgets_only_unused_retry_permission_for_this_member(configured, monkeypatch, tmp_path):
    from mobe.core.domain.messaging.inbox.batch.service import capture_batch
    from tests.daemon.inbox.authority.full_writer.custody.test_member_turns import opened
    from tests.daemon.inbox.authority.full_writer.support import _message

    rig = configured
    app = rig.app
    native = takeover(None)
    native.pop("connector")
    assert app.start_agent(native)["ok"]
    actor = app.agents.require("foo").uri
    database = tmp_path / "inbox.sqlite3"
    with opened(database) as inbox:
        for key in ("first", "second"):
            assert inbox.receive(replace(_message(key), recipient=actor)).accepted
        batch = capture_batch(inbox, actor, keys=(actor,))
        ids = tuple(item.message_id for item in batch.items)
        assert ids == ("first", "second")
        assert inbox.reserve_member_delivery(actor, "foo", "old", ids[0], ids, batch_cursor=batch.cursor)["reserved"]
        assert inbox.retry_member_delivery(actor, "foo", ids[0], 1)["authorized"]
        prior = inbox.member_delivery(actor, "foo", ids[0])
        assert prior["state"] == "retry_authorized"
        for member, key in (("other", "other-message"), ("foo", "accepted")):
            assert inbox.receive(replace(_message(key), recipient=actor)).accepted
            assert inbox.reserve_member_delivery(actor, member, "old", key, (key,))["reserved"]
        assert inbox.retry_member_delivery(actor, "other", "other-message", 1)["authorized"]
        assert inbox.confirm_member_delivery(actor, "foo", "old", "accepted", 1, "turn")
    with opened(database) as inbox, monkeypatch.context() as patch:
        patch.setattr(app, "_inbox", inbox)
        assert inbox.member_delivery(actor, "foo", ids[0]) == prior
        request = switch(rig, None)
        assert inbox.member_delivery(actor, "foo", ids[0]) == prior
        assert app.start_agent(request)["accepted"]
        assert app.start_agent(takeover(request["connector"]["version"]))["ok"]
    with opened(database) as inbox, monkeypatch.context() as patch:
        patch.setattr(app, "_inbox", inbox)
        assert inbox.member_delivery(actor, "other", "other-message")["state"] == "retry_authorized"
        assert inbox.member_delivery(actor, "foo", "accepted")["turnId"] == "turn"
        retry = (actor, "foo", "after", ids[0], ids)
        assert not inbox.reserve_member_delivery(*retry, batch_cursor=batch.cursor, expected_attempt=1)["reserved"]
        assert inbox.member_delivery(actor, "foo", ids[0]) == {**prior, "state": "unknown"}
        assert authorize(app, actor, ids[0])["authorized"]
        assert inbox.reserve_member_delivery(*retry, batch_cursor=batch.cursor, expected_attempt=1) == {
            "reserved": True, "attempt": 2,
        }


@pytest.mark.parametrize("failure", ["inventory", "before-stop", "unconfirmed-retry-cleanup"])
def test_interrupted_first_handover_fences_native_session_until_verified_stop(configured, monkeypatch, failure):
    rig = configured
    app = rig.app
    native = takeover(None)
    native.pop("connector")
    launch = rig.launcher.start

    def launch_with_session(spec):
        process = launch(spec)
        process.session_ref = "native-session"
        process.worker_channel = SimpleNamespace(session_ref="worker-session")
        return process

    with monkeypatch.context() as patch:
        patch.setattr(rig.launcher, "start", launch_with_session)
        assert app.start_agent(native)["ok"]
    agent = app.agents.require("foo")
    old = rig.launcher.launches[-1][-1]
    spec, = app.desired_state.load().harnesses
    connector = app._member_terminal_connector
    assert spec.session_ref == "native-session"
    session = app._worker_session_ref(agent.uri)
    assert session == "worker-session" and connector.automatic_restore_allowed(spec)
    assert app._fence_interactive_session(agent.uri, {"sessionRef": session}) == agent.uri
    original = ObservedTerminal(MemberTerminalKey(agent.agent_id, "foo", "tui"),
                                "ref", TerminalEvidence.LIVE, "spec", "core", "old")
    rig.supervisor.rows = (original,)
    request = switch(rig, None)

    def interrupt(*args, **kwargs):
        raise DaemonRequestError("SERVICE_UNAVAILABLE", "Interrupted before stop")

    with monkeypatch.context() as patch:
        if failure == "inventory":
            patch.setattr(app._inbox, "member_deliveries", lambda *a, **kw: [
                {"seq": 7, "state": "broken", "messageIds": ["d2"]},
            ])
        elif failure == "unconfirmed-retry-cleanup":
            patch.setattr(app._inbox, "expire_member_retries", lambda *a: False)
        else:
            patch.setattr(app, "_run_lifecycle_operation", interrupt)
        with pytest.raises(DaemonRequestError):
            app.start_agent(request)
    assert status(rig)["state"] == "stopping"
    with pytest.raises(DaemonRequestError) as refused:
        authorize(app, agent.uri, "before-stop")
    assert refused.value.code == "SERVICE_UNAVAILABLE"
    assert old.running and not rig.supervisor.launches
    assert not connector.automatic_restore_allowed(spec)
    with monkeypatch.context() as patch:
        cache = SimpleNamespace(session_ref_by_actor={agent.uri: session})
        patch.setattr(app, "_current_worker_snapshot", lambda: cache)
        assert app._worker_session_ref(agent.uri) is None
    with pytest.raises(DaemonRequestError):
        app._fence_interactive_session(agent.uri, {"sessionRef": session})
    app._release_agent_binding(agent.uri)
    app._seed_agent_bindings()
    assert not connector.automatic_restore_allowed(spec)
    assert app._worker_session_ref(agent.uri) is None
    assert old.running and not rig.supervisor.launches
    rig.supervisor.rows = (replace(original, launch_id="stranger"),)
    with pytest.raises(DaemonRequestError):
        resume(rig, request["connector"]["version"])
    assert not rig.supervisor.removed and not rig.supervisor.launches
    rig.supervisor.rows = (original,)
    stop = rig.supervisor.stop_member_terminal

    def lost_receipt(terminal):
        stop(terminal)
        raise RuntimeError("Lost hc receipt")

    with monkeypatch.context() as patch:
        patch.setattr(rig.supervisor, "stop_member_terminal", lost_receipt)
        with pytest.raises(DaemonRequestError):
            resume(rig, request["connector"]["version"])
    assert rig.supervisor.removed == [original] and not rig.supervisor.launches
    assert status(rig)["state"] == "stopping"
    assert resume(rig, request["connector"]["version"])["accepted"]
    assert not old.running and len(rig.supervisor.launches) == 1


def test_partial_codex_stop_cannot_approve_a_different_role_or_launch(configured):
    from mobe.core.app.application.actors.communications.operator.source import source_for

    app = configured.app
    native = takeover(None)
    native.pop("connector")
    assert app.start_agent(native)["ok"]
    source = source_for(app, "foo")
    key = MemberTerminalKey(source.agent.agent_id, "foo", "tui")
    viewer = ObservedTerminal(key, "tui", TerminalEvidence.LIVE, "spec", "core", "pair")
    server = replace(viewer, key=replace(key, role="app-server"), ref="server")
    source = replace(source, row=replace(source.row, harness="codex", model_binding=None),
                     live=(viewer, server))
    approved = source.key
    assert len(approved) <= 256
    assert replace(source, live=(server, viewer)).key == approved
    remaining = replace(source, live=(server,))
    assert remaining.key != approved and remaining.retiring(approved)
    assert replace(source, live=()).retiring(approved)
    assert not replace(remaining, token="other").retiring(approved)
    assert not replace(remaining, orgs=[{"spaceId": "other"}]).retiring(approved)
    for field in ("key", "ref", "spec_digest", "core_id", "launch_id"):
        other = replace(server, **{field: key if field == "key" else "other"})
        assert not replace(source, live=(other,)).retiring(approved)


def test_takeover_releases_the_binding_rebuilt_on_daemon_restart(configured):
    rig = configured
    version = start(rig)
    app = rig.app
    uri = app.agents.require("foo").uri
    app._release_agent_binding(uri)
    app._seed_agent_bindings()
    assert app._agent_liveness.binding(uri).operation_id is None
    assert app.start_agent(takeover(version))["ok"]
    assert app._agent_liveness.binding(uri).harness == "claude"


@pytest.mark.parametrize(("models", "code", "reason"), [
    ((), "TARGET_NOT_FOUND", "model-not-found"),
    (("group/other",), "TARGET_NOT_FOUND", "model-not-found"),
    (None, "SERVICE_UNAVAILABLE", "gateway-unavailable"),
])
def test_refused_native_handover_preserves_the_declared_launch_error(configured, models, code, reason):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    version = start(configured)
    app = configured.app
    app.model_provider.models = models
    with connected(configured) as (old, _):
        with pytest.raises(DaemonRequestError) as failure:
            METHOD_REGISTRY.invoke(app, "agent.start", takeover(version), trusted_message_origin="ipc")
        assert failure.value.code == code
        assert failure.value.data["phase"] == "admission"
        assert failure.value.data["reason"] == reason
        assert old.reachable() and not configured.supervisor.removed
