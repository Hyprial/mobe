"""Serving local-operator admissions pin the device operation and the current login."""

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
from dataclasses import replace
import sqlite3
from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.app.application.wiring.services import _WiringServicesMixin
from mobe.core.app.onboarding.lifecycle.user_cell import ensure_login_cell
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent
from mobe.core.domain.cells.kinds.user.impl.records import OwnerDeviceRecords
from mobe.core.domain.cells.kinds.user.user_key import crypto
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs, OrgFsError
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.core.runtime.ports import StorageError
from mobe.identity import IdentityTransactionLock, read_identity_snapshot, read_login_generation
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.cells.user.test_login_recovery import commit

PHONE = "d." + "1" * 32
WORKER_ENV = ("MOBE_WORKER_ACTOR", "MOBE_WORKER_SESSION_REF", "MOBE_MANAGED_WORKER")


class Application(_IpcDispatchMixin, _WiringServicesMixin):
    def __init__(self, home, fs):
        self.mobe_home = home
        self.state_dir = home / "state"
        self.fs = fs
        self.owner, self.user_issuer, self.user_id = "alice", "https://issuer.example.test", "12345678-1234-4321-8123-123456789abc"
        self._restore_done = Event()
        self._restore_done.set()
        self._inbox = self._harnesses = self._presence = object()
        self._ipc_peer = SimpleNamespace(pid=1003)

    def _require_orgfs_runtime(self):
        return SimpleNamespace(facade=self.fs)


@pytest.fixture
def owner_app(tmp_path):
    home = tmp_path / "owner"
    commit(home)
    app = Application(home, LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    with IdentityTransactionLock.acquire(home):
        ensure_login_cell(home, app.state_dir, read_identity_snapshot(home))
    return app


def signed(app, state, *, generation=1, keys=None):
    return DeviceEvent.sign(CellIdentity("user:u." + app.user_id, app.user_issuer, "user:alice", True),
                            PHONE, generation, state, *(keys or crypto.generate()))


def approve(app, event, *, origin="ipc", **overrides):
    params = {"event": event.wire(), "loginGeneration": read_login_generation(app.mobe_home), **overrides}
    return app.handle("user.device.approve", params, _trusted_message_origin=origin)


def test_owner_approves_exact_operation_reloads_and_refuses_stale_generation(owner_app):
    app = owner_app
    key = crypto.generate()
    active = signed(app, "active", keys=key)
    revoked = signed(app, "revoked", keys=key)
    assert approve(app, active) == {"device": PHONE, "state": "active", "scope": "local", "loginGeneration": 1}
    restarted = Application(app.mobe_home, app.fs)
    assert approve(restarted, revoked)["state"] == "revoked"
    assert approve(restarted, active)["state"] == "revoked"
    generation = read_login_generation(app.mobe_home)
    approval_files = app.state_dir / "owner-device-approvals"
    original_approvals = {p.name: p.read_bytes() for p in approval_files.glob("*.json")}
    assert len(original_approvals) == 2
    commit(app.mobe_home)
    assert local_state(restarted) == {
        "device": PHONE, "state": "revoked", "scope": "local",
        "historyVerification": "approval-required",
        "loginGeneration": read_login_generation(app.mobe_home),
    }
    with pytest.raises(DaemonRequestError):
        approve(app, signed(app, "active", generation=2), loginGeneration=generation)
    assert approve(app, revoked)["state"] == "revoked"
    assert {p.name: p.read_bytes() for p in approval_files.glob("*.json")} == original_approvals


@pytest.mark.parametrize("origin,extra,code", [
    *((origin, {}, ipc_errors.LOCAL_OPERATOR_REQUIRED) for origin in ("worker", "http", "mobile", None)),
    ("ipc", {"actor": "user:alice"}, ipc_errors.INVALID_ARGUMENT),
    ("ipc", {"sessionRef": "s"}, ipc_errors.INVALID_ARGUMENT),
])
def test_signed_event_cannot_authorize_a_relay_or_an_undeclared_field(owner_app, origin, extra, code):
    with pytest.raises(DaemonRequestError) as refused:
        approve(owner_app, signed(owner_app, "active"), origin=origin, **extra)
    assert refused.value.code == code
    assert owner_app.fs.spaces() == ()


def test_foreign_subject_or_lost_revocation_evidence_keeps_projection_closed(owner_app):
    app = owner_app
    event = signed(app, "revoked")
    with pytest.raises(DaemonRequestError):
        approve(app, replace(event, authority="user:u.other"))
    assert approve(app, event)["state"] == "revoked"
    detached = Application(app.mobe_home, LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    with pytest.raises(DaemonRequestError):
        approve(detached, signed(app, "active"))


def local_state(app, device=PHONE):
    return app.handle("user.device.status", {"device": device}, _trusted_message_origin="ipc")


def test_status_reads_local_records_without_writing_or_selecting_a_receiver(owner_app):
    app = owner_app
    refreshed = Event()
    app._owner_device_endpoint = SimpleNamespace(restore_selected=refreshed.set)
    before = local_state(app)
    assert not refreshed.is_set()
    assert before == {"device": PHONE, "state": "absent", "scope": "local", "loginGeneration": 1,
                      "historyVerification": "approval-required"}
    assert app.fs.spaces() == ()
    assert not (app.state_dir / "owner-device-approvals").exists()
    approve(app, signed(app, "active"), loginGeneration=before["loginGeneration"])
    assert refreshed.is_set()
    restarted = Application(app.mobe_home, app.fs)
    assert local_state(restarted) == {**before, "state": "active", "historyVerification": "pairing-required"}
    assert getattr(restarted, "_owner_device_installation", None) is None
    detached = Application(app.mobe_home, LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    with pytest.raises(DaemonRequestError) as refused:
        local_state(detached)
    assert refused.value.code == ipc_errors.DAEMON_UNAVAILABLE


def test_history_requires_both_local_approval_and_confirmed_pairing(owner_app, monkeypatch):
    from mobe.core.app.composition.cell_delivery import approval

    keys = crypto.generate()
    event = signed(owner_app, "active", keys=keys)
    assert "historyVerification" not in approve(owner_app, event)
    monkeypatch.setattr(approval, "local_signing_identity", lambda app: (PHONE, keys))
    proposed = approval.owner_pairing(owner_app, "propose", {
        "device": PHONE, "keyId": event.key_id, "loginGeneration": 1,
    })
    assert local_state(owner_app)["historyVerification"] == "pairing-required"
    approval.owner_pairing(owner_app, "confirm", {**proposed, "loginGeneration": 1})
    restarted = Application(owner_app.mobe_home, owner_app.fs)
    assert local_state(restarted)["historyVerification"] == "local-pairing-recorded"
    approve(restarted, signed(restarted, "revoked", generation=2, keys=keys))
    assert local_state(restarted)["historyVerification"] == "approval-required"


@pytest.mark.parametrize(("verification", "hint"), [
    ("pairing-required", "complete device verification and pairing"),
    ("local-pairing-recorded", "Delivery is not confirmed here"),
])
def test_cli_history_status_is_local_and_does_not_trigger_pairing(monkeypatch, verification, hint):
    from typer.testing import CliRunner
    from mobe.cli.commands.common.services import get_services
    from mobe.cli.runtime.entry import app as cli

    for name in WORKER_ENV:
        monkeypatch.delenv(name, raising=False)
    calls = []

    def request(_self, method, params):
        calls.append((method, params))
        return {"device": PHONE, "state": "active", "scope": "local",
                "loginGeneration": 1, "historyVerification": verification}

    monkeypatch.setattr(type(get_services().runtime), "request", request)
    result = CliRunner().invoke(cli, ["user", "device", "status", PHONE])
    assert result.exit_code == 0 and hint in result.stdout
    assert calls == [("user.device.status", {"device": PHONE})]


def test_operator_cli_reads_status_and_submits_exact_event(owner_app, monkeypatch, tmp_path):
    import json
    from typer.testing import CliRunner
    from mobe.cli.commands.common.root import app as cli
    from mobe.cli.commands.common.services import get_services
    import mobe.cli.runtime.entry  # noqa: F401

    requests = []

    def request(_self, method, params):
        requests.append((method, params))
        return owner_app.handle(method, params, _trusted_message_origin="ipc")

    for name in WORKER_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(type(get_services().runtime), "request", request)
    invoke = CliRunner().invoke
    result = invoke(cli, ["user", "device", "status", PHONE, "--json"])
    assert result.exit_code == 0, result.output
    generation = json.loads(result.stdout)["loginGeneration"]
    assert json.loads(result.stdout)["historyVerification"] == "approval-required"
    human = invoke(cli, ["user", "device", "status", PHONE])
    assert human.exit_code == 0 and "verify the device" in human.stdout
    assert "Agent history" in human.stdout
    wire = signed(owner_app, "revoked").wire()
    source = tmp_path / "signed-event.json"
    source.write_text(json.dumps(wire))
    command = ["user", "device", "approve", "--event-file", str(source), "--login-generation", str(generation), "--json"]
    result = invoke(cli, command)
    assert result.exit_code == 0, result.output
    assert requests[-1] == ("user.device.approve", {"event": wire, "loginGeneration": generation})
    assert json.loads(result.stdout)["state"] == "revoked"
    monkeypatch.setenv("MOBE_WORKER_ACTOR", "synthetic-worker")
    from_agent = invoke(cli, command)
    assert from_agent.exit_code == 0, from_agent.output
    assert json.loads(from_agent.stdout)["state"] == "revoked"
    assert [method for method, _ in requests] == ["user.device.status", "user.device.status",
                                                  "user.device.approve", "user.device.approve"]


def test_device_approval_failure_before_private_write_is_unavailable(owner_app, monkeypatch):
    app = owner_app
    event = signed(app, "revoked")

    def refuse_runtime():
        raise OSError("runtime unavailable")

    monkeypatch.setattr(app, "_require_orgfs_runtime", refuse_runtime)
    with pytest.raises(DaemonRequestError) as failure:
        approve(app, event)
    assert failure.value.code == ipc_errors.DAEMON_UNAVAILABLE


def test_device_approval_failure_inside_private_write_is_unavailable(owner_app, monkeypatch):
    app = owner_app
    event = signed(app, "revoked")
    from mobe.core.edge.adapters.storage.replicated_spaces.storage import owner_records

    def refuse_private_write(*_args, **_kwargs):
        raise OSError("private write unavailable")

    monkeypatch.setattr(owner_records, "write_private_file_atomic", refuse_private_write)
    with pytest.raises(DaemonRequestError) as failure:
        approve(app, event)
    assert failure.value.code == ipc_errors.DAEMON_UNAVAILABLE


@pytest.mark.parametrize("error", [sqlite3.Error("database unavailable"), CellError("record-invalid")])
def test_device_approval_failure_after_private_write_is_unknown(owner_app, monkeypatch, error):
    app = owner_app
    event = signed(app, "revoked")

    def refuse_append(self, _wire):
        raise error

    monkeypatch.setattr(OwnerDeviceRecords, "append", refuse_append)
    with pytest.raises(DaemonRequestError) as failure:
        approve(app, event)
    assert (failure.value.code, failure.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"}
    )


def test_interrupted_orgfs_append_retries_only_the_original_event(owner_app, monkeypatch):
    app = owner_app
    event = signed(app, "revoked")
    write = app.fs.write_text
    writes = []

    def interrupt(space_id, path, *args, **kwargs):
        if path.startswith("user-device.") and not writes:
            writes.append(path)
            raise OSError("isolated simulated interruption")
        return write(space_id, path, *args, **kwargs)

    monkeypatch.setattr(app.fs, "write_text", interrupt)
    with pytest.raises(DaemonRequestError) as failure:
        approve(app, event)
    assert (failure.value.code, failure.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"}
    )
    restarted = Application(app.mobe_home, app.fs)
    with pytest.raises(DaemonRequestError):
        local_state(restarted)
    assert approve(restarted, event)["state"] == "revoked"
    assert local_state(restarted)["state"] == "revoked"
    for space in app.fs.spaces():
        assert [node.name for node in app.fs.listdir(space.space_id, "")] == writes


def test_private_write_failure_after_file_exists_is_unknown(owner_app, monkeypatch):
    app = owner_app
    event = signed(app, "active")
    from mobe.core.edge.adapters.storage.replicated_spaces.storage import owner_records

    def write_then_fail(path, content, **_kwargs):
        path.write_bytes(content)
        raise OSError("private write interrupted after creation")

    monkeypatch.setattr(owner_records, "write_private_file_atomic", write_then_fail)
    with pytest.raises(DaemonRequestError) as failure:
        approve(app, event)
    assert (failure.value.code, failure.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"}
    )
    assert list((app.state_dir / "owner-device-approvals").glob("*.json"))


def test_private_write_stat_failure_is_unknown(owner_app, monkeypatch):
    app = owner_app
    event = signed(app, "active")
    from mobe.core.edge.adapters.storage.replicated_spaces.storage import owner_records

    failed = False
    real_stat = owner_records.Path.stat
    approval_dir = app.state_dir / "owner-device-approvals"

    def refuse_private_write(*_args, **_kwargs):
        nonlocal failed
        failed = True
        raise OSError("private write interrupted")

    def refuse_stat(path, *args, **kwargs):
        if failed and path.parent == approval_dir:
            raise OSError("private file inspection failed")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(owner_records, "write_private_file_atomic", refuse_private_write)
    monkeypatch.setattr(owner_records.Path, "stat", refuse_stat)
    with pytest.raises(DaemonRequestError) as failure:
        approve(app, event)
    assert (failure.value.code, failure.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"}
    )


@pytest.mark.parametrize("commit_state", ["unknown", "saved"])
def test_unknown_device_write_preserves_commit_state(owner_app, monkeypatch, commit_state):
    app = owner_app
    event = signed(app, "active")
    real = app.fs.write_text

    def uncertain(space_id, path, *args, **kwargs):
        if path.startswith("user-device."):
            raise OrgFsError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": commit_state})
        return real(space_id, path, *args, **kwargs)

    monkeypatch.setattr(app.fs, "write_text", uncertain)
    with pytest.raises(DaemonRequestError) as refused:
        approve(app, event)
    assert (refused.value.code, refused.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": commit_state}
    )


@pytest.mark.parametrize(
    "error",
    (
        OrgFsError("unavailable"),
        StorageError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"}),
    ),
)
def test_device_reply_failure_after_append_is_saved(owner_app, monkeypatch, error):
    app = owner_app
    event = signed(app, "active")

    def fail_registry(self, **_kwargs):
        raise error

    monkeypatch.setattr(OwnerDeviceRecords, "registry", fail_registry)
    with pytest.raises(DaemonRequestError) as failure:
        approve(app, event)
    assert (failure.value.code, failure.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "saved"}
    )


def test_device_lock_exit_failure_after_append_is_saved(owner_app, monkeypatch):
    app = owner_app
    event = signed(app, "active")
    real_close = IdentityTransactionLock.close

    def fail_close(lock):
        real_close(lock)
        raise OSError("lock release failed")

    monkeypatch.setattr(IdentityTransactionLock, "close", fail_close)
    with pytest.raises(DaemonRequestError) as failure:
        approve(app, event)
    assert (failure.value.code, failure.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "saved"}
    )


def test_device_endpoint_restore_failure_after_append_is_saved(owner_app):
    app = owner_app
    event = signed(app, "active")
    app._owner_device_endpoint = SimpleNamespace(
        restore_selected=lambda: (_ for _ in ()).throw(OSError("restore failed"))
    )
    with pytest.raises(DaemonRequestError) as failure:
        approve(app, event)
    assert (failure.value.code, failure.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "saved"}
    )


def test_serving_application_composes_owner_orgfs_from_the_bound_home(tmp_path, monkeypatch):
    from tests.daemon.onboarding.wire.wire_support import commit_test_account
    from tests.support.golden.app import build_golden_daemon, close_golden_daemon, release_determinism

    built = build_golden_daemon(tmp_path, monkeypatch, bound_owner=True)
    app = built.app
    try:
        commit_test_account(app.mobe_home, owner=app.owner, issuer=app.user_issuer, user_id=app.user_id)
        with IdentityTransactionLock.acquire(app.mobe_home):
            ensure_login_cell(app.mobe_home, app.state_dir, read_identity_snapshot(app.mobe_home))
        app._ipc_peer.pid = 1003
        previous = local_state(app)
        assert previous["state"] == "absent"
        identity = CellIdentity("user:u." + app.user_id, app.user_issuer, "user:" + app.owner, True)
        authorized = DeviceEvent.sign(identity, PHONE, 1, "revoked", *crypto.generate())
        assert approve(app, authorized, loginGeneration=previous["loginGeneration"])["state"] == "revoked"
        assert local_state(app)["state"] == "revoked"
    finally:
        close_golden_daemon(app)
        release_determinism()


def test_corrupt_replicated_event_fails_as_unavailable(owner_app):
    import json

    event = signed(owner_app, "active")
    approve(owner_app, event)
    space, = owner_app.fs.spaces()
    node, = owner_app.fs.listdir(space.space_id, "")
    owner_app.fs.write_text(space.space_id, node.path, json.dumps({**event.wire(), "state": ["active"]}))
    with pytest.raises(DaemonRequestError) as refused:
        local_state(owner_app)
    assert refused.value.code == ipc_errors.DAEMON_UNAVAILABLE


def test_register_local_signs_only_the_confirmed_device_key_and_generation(owner_app):
    from mobe.core.app.user_key.ipc import signer_for
    from mobe.identity import DeviceRecord, write_device_record

    app = owner_app
    device = "d.11111111111141118111111111111111"
    write_device_record(app.mobe_home, DeviceRecord("test", app.owner, "nodekey:testserver", "nodekey:testclient", device_uid=device[2:], name="test"))
    key = signer_for(app).store.ensure()
    params = {"device": device, "keyId": key["keyId"], "generation": 1, "state": "active", "loginGeneration": 1}
    def register(overrides, origin="ipc"):
        return app.handle("user.device.registerLocal", {**params, **overrides}, _trusted_message_origin=origin)

    for invalid in ({"keyId": "other"}, {"device": PHONE}, {"loginGeneration": 2}):
        with pytest.raises(DaemonRequestError):
            register(invalid)
    with pytest.raises(DaemonRequestError):
        register({}, origin="worker")
    assert local_state(app, device)["state"] == "absent"
    result = register({})
    event = DeviceEvent.read(CellIdentity("user:u." + app.user_id, app.user_issuer, "user:alice", True), result["event"])
    assert event.device == device and event.public_key == key["publicKey"] and event.generation == 1
    assert result["state"] == "active" and register({}) == result
    assert register({"state": "revoked"})["state"] == "revoked"
    assert register({})["state"] == "revoked"


@pytest.mark.parametrize("action", ["propose", "confirm", "join"])
def test_pairing_requires_operator_ipc_before_accessing_the_record(owner_app, action):
    method = f"user.device.pairing.{action}"
    for origin in ("http", "worker", "mobile", None):
        with pytest.raises(DaemonRequestError) as denied:
            owner_app.handle(method, {}, _trusted_message_origin=origin)
        assert denied.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED


def test_pairing_cli_transports_public_records_and_explicit_fingerprints(owner_app, tmp_path, monkeypatch):
    import hashlib
    import json
    from typer.testing import CliRunner
    from mobe.cli.commands.common.root import app as cli
    from mobe.cli.commands.common.services import get_services
    import mobe.cli.runtime.entry  # noqa: F401

    event = signed(owner_app, "active").wire()
    proof = {key: event[key] for key in ("device", "keyId", "signature")}
    proposal = {
        "purpose": "mobe-user-cell-pairing-v1", "authority": event["authority"], "issuer": event["issuer"],
        "initialDevice": PHONE, "roster": [event], "proof": proof,
    }
    confirmed = {**proposal, "confirmation": proof}
    fingerprint = hashlib.sha256(json.dumps(proposal, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    calls = []

    def pairing(action, params):
        calls.append((action, params))
        return {"record": proposal if action == "propose" else confirmed, "fingerprint": fingerprint}

    for var in WORKER_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(owner_app, "owner_device_pairing", pairing)
    monkeypatch.setattr(type(get_services().runtime), "request", lambda _, method, params:
                        owner_app.handle(method, params, _trusted_message_origin="ipc"))
    runner = CliRunner()

    def invoke(action, *args):
        return runner.invoke(cli, ["user", "device", "pairing", action, "--login-generation", "1", *args])

    output = invoke("propose", PHONE, "--key-id", event["keyId"])
    assert output.exit_code == 0, output.output
    assert json.loads(output.stdout)["record"] == proposal
    assert calls == [("propose", {"device": PHONE, "keyId": event["keyId"], "loginGeneration": 1})]
    record_file = tmp_path / "pairing.json"
    for action, record in (("confirm", proposal), ("join", confirmed)):
        record_file.write_text(output.stdout)
        output = invoke(action, "--record-file", str(record_file), "--fingerprint", fingerprint, "--json")
        assert output.exit_code == 0, output.output
        assert calls[-1] == (action, {"record": record, "fingerprint": fingerprint, "loginGeneration": 1})
        assert json.loads(output.stdout) == {"ok": True, "record": confirmed, "fingerprint": fingerprint}

    record_file.write_text(json.dumps({"record": proposal, "fingerprint": fingerprint}))
    rejected = invoke("join", "--record-file", str(record_file), "--fingerprint", fingerprint, "--json")
    assert rejected.exit_code != 0, rejected.output
    assert json.loads(rejected.stdout)["ok"] is False
    with pytest.raises(DaemonRequestError) as unconfirmed:
        owner_app.handle("user.device.pairing.join", {
            "record": proposal, "fingerprint": fingerprint, "loginGeneration": 1,
        }, _trusted_message_origin="ipc")
    assert unconfirmed.value.code == ipc_errors.INVALID_ARGUMENT
    missing = invoke("confirm", "--record-file", str(record_file))
    assert missing.exit_code != 0
    monkeypatch.setenv("MOBE_WORKER_ACTOR", "synthetic-worker")
    worker = invoke("confirm", "--record-file", str(record_file), "--fingerprint", fingerprint, "--json")
    assert worker.exit_code == 0, worker.output
    assert len(calls) == 4


@pytest.mark.parametrize("action", ["vote", "select"])
def test_receiver_operations_reject_remote_origins_before_reading_votes(owner_app, action):
    for origin in ("http", "worker", "mobile", None):
        with pytest.raises(DaemonRequestError) as denied:
            owner_app.handle(f"user.device.receiver.{action}", {}, _trusted_message_origin=origin)
        assert denied.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED


def test_receiver_cli_passes_the_exact_vote_for_one_route_and_revision(owner_app, tmp_path, monkeypatch):
    import json
    from typer.testing import CliRunner
    from mobe.cli.commands.common.root import app as cli
    from mobe.cli.commands.common.services import get_services
    import mobe.cli.runtime.entry  # noqa: F401

    event = signed(owner_app, "active").wire()
    selection = {"device": PHONE, "epoch": 1, "adapter": "work", "route": "inbox"}
    proof = {key: event[key] for key in ("device", "keyId", "signature")}
    common = {"fingerprint": "a" * 64, "loginGeneration": 1, "expectRevision": 2, "adapter": "work", "route": "inbox"}
    vote = {"selection": selection, "expectRevision": 2, "approval": proof}
    result = {"selection": selection, "revision": 3}
    calls = []

    def receiver(action, params):
        calls.append((action, params))
        return vote if action == "vote" else result

    for name in WORKER_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(owner_app, "owner_device_receiver", receiver)
    monkeypatch.setattr(type(get_services().runtime), "request", lambda _, method, params:
                        owner_app.handle(method, params, _trusted_message_origin="ipc"))
    runner = CliRunner()
    options = ["--adapter", "work", "--route", "inbox", "--expect-revision", "2",
               "--login-generation", "1", "--fingerprint", common["fingerprint"]]

    def invoke(action, *args):
        return runner.invoke(cli, ["user", "device", "receiver", action, *options, *args])

    recorded = invoke("vote")
    assert recorded.exit_code == 0, recorded.output
    assert json.loads(recorded.stdout) == {"ok": True, **vote}
    source = tmp_path / "approval.json"
    source.write_text(recorded.stdout)
    selected = invoke("select", "--approval-file", str(source), "--json")
    assert selected.exit_code == 0, selected.output
    assert json.loads(selected.stdout) == {"ok": True, **result}
    assert calls == [("vote", common), ("select", {**common, "approvals": {PHONE: proof}})]
    assert invoke("select", "--json").exit_code == 0
    assert calls[-1] == ("select", common)
    source.write_text(json.dumps({**vote, "expectRevision": 3}))
    rejected = invoke("select", "--approval-file", str(source), "--json")
    assert json.loads(rejected.stdout)["code"] == ipc_errors.INVALID_ARGUMENT
    assert len(calls) == 3
