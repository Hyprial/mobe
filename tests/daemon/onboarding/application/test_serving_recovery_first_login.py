"""Serving recovery after a promoted first login (Z-5).

A start that promoted a bootstrap runs the recovery pass too: when the first
login left the device unregistered and the initialize receipt ``promoting``, the
pass registers the device, ensures the user key after it, and completes the
receipt.  Real ``OperationService`` journal under ``tmp_path`` and fake ports.
"""

from __future__ import annotations

import pytest

from mobe.core.app.application.onboarding.account_lifecycle import (
    ServingOnboardingGateway,
)
from mobe.core.app.application.onboarding.lifecycle.recovery import _relogin_device_block
from mobe.identity import IdentityTransactionLock

from tests.daemon.onboarding.application.test_serving_recovery import (
    OWNER,
    Home,
    _bootstrap,
    _device,
)


class KeyRecorder:
    def __init__(self, home: Home) -> None:
        self.home = home
        self.calls: list[tuple] = []
        self.device_at_call: list[object] = []

    def __call__(self, home_dir, state_dir, owner, device, _identity):
        self.calls.append((home_dir, state_dir, owner, device))
        self.device_at_call.append(self.home.device)
        return {"state": "unbound", "code": "USER_KEY_UNBOUND"}


def _promoted_gateway(home: Home, accepted, completed: list, keys) -> ServingOnboardingGateway:
    gateway = ServingOnboardingGateway(
        operations=home.service,
        home=home.dir,
        state_dir=home.service.root.parent,
        complete_initialize=lambda: completed.append(True),
        promotion_operation_id=accepted.operation_id,
        identity_reader=home.read_identity,
        device_reader=lambda _home: home.device,
        journal_reader=lambda root: home.journal_reader(root),
        provisioner=home.provisioner,
    )
    gateway._recovery._user_key = keys
    return gateway


def test_a_promoted_start_runs_recovery_and_registers_a_missing_device(tmp_path):
    home = Home(tmp_path)
    accepted = home.accept()
    completed: list[bool] = []
    keys = KeyRecorder(home)
    gateway = _promoted_gateway(home, accepted, completed, keys)
    gateway._finalizer.mark_generation_migrated()

    gateway.on_daemon_ready()

    assert gateway._recovery.join(10) is True
    assert completed == [True]
    assert home.provisioner.calls == 1
    assert home.device is not None and home.device.owner == OWNER
    assert home.initialize_states() == [(OWNER, "completed")]


def test_the_user_key_is_ensured_after_the_device_and_only_then(tmp_path):
    home = Home(tmp_path)
    accepted = home.accept()
    keys = KeyRecorder(home)
    gateway = _promoted_gateway(home, accepted, [], keys)
    gateway._finalizer.mark_generation_migrated()

    gateway.on_daemon_ready()
    assert gateway._recovery.join(10) is True

    assert len(keys.calls) == 1
    home_dir, state_dir, owner, device = keys.calls[0]
    assert (home_dir, state_dir, owner) == (home.dir, tmp_path, OWNER)
    assert device is home.device
    assert keys.device_at_call == [home.device]


def test_a_start_whose_device_was_ready_runs_recovery_as_a_no_op(tmp_path):
    home = Home(tmp_path, device=_device())
    accepted = home.accept()
    home.service.mark_initialize(_bootstrap(), accepted.operation_id, "completed")
    keys = KeyRecorder(home)
    gateway = _promoted_gateway(home, accepted, [], keys)
    gateway._finalizer.mark_generation_migrated()

    gateway.on_daemon_ready()

    assert gateway._recovery.join(10) is True
    assert home.provisioner.calls == 0
    assert keys.calls == []
    assert home.initialize_states() == [(OWNER, "completed")]


def test_a_busy_identity_transaction_skips_the_user_key_but_completes_initialize(
    tmp_path, monkeypatch
):
    from mobe.core.app.application.onboarding.lifecycle import recovery

    monkeypatch.setattr(recovery, "_KEY_LOCK_SECONDS", 0.2)
    home = Home(tmp_path)
    home.accept()
    keys = KeyRecorder(home)
    recovering = home.recovery()
    recovering._user_key = keys

    with IdentityTransactionLock.acquire(home.dir, timeout=0):
        assert recovering.run() == "resumed"

    assert keys.calls == []
    assert home.initialize_states() == [(OWNER, "completed")]
    assert home.device is not None


def test_a_user_key_failure_never_blocks_the_initialize_receipt(tmp_path):
    home = Home(tmp_path)
    home.accept()
    recovering = home.recovery()

    def broken(*_args):
        raise RuntimeError("controlled key failure")

    recovering._user_key = broken

    assert recovering.run() == "resumed"
    assert home.initialize_states() == [(OWNER, "completed")]


def test_relogin_device_block_passes_a_null_code_through():
    record = type("Record", (), {"device_id": "device-0001", "key_generation": 1})()
    block = _relogin_device_block(
        ready=True, record=record, user_key={"state": "bound", "code": None}
    )
    assert block["userKey"] == {"state": "bound", "code": None}


def _interrupted_app(
    home, monkeypatch, *, state="unknown", login=True, automatic=True, key_suffix="a" * 32,
    principal_owner=OWNER, isolated=False,
):
    from threading import Event
    from types import SimpleNamespace

    from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin, account_lifecycle
    from mobe.core.app.daemon_wiring.onboarding.org_registry import OrgRegistryLifecycle

    if login:
        control = _bootstrap()
        auth = home.service.begin_auth(control, "login", "first-login-test", "op-first-login")
        home.service.mark_authenticated(control, auth.operation_id, OWNER)
    key = "first-login-initialize-" + key_suffix if automatic else "manual-initialize"
    receipt = home.accept(key=key)
    home.service.mark_initialize(_bootstrap(), receipt.operation_id, state)
    gateway = home.gateway()
    monkeypatch.setattr(account_lifecycle, "startup_decision", lambda **kwargs: SimpleNamespace(mode="serving"))
    monkeypatch.setattr(account_lifecycle, "ServingOnboardingGateway", lambda **kwargs: gateway)
    monkeypatch.setattr(type(home.service), "open", lambda root: home.service)
    calls = []
    app = _OnboardingAssemblyMixin()
    app.mobe_home = home.dir
    app.state_dir = home.service.root.parent
    app.user_issuer = "https://issuer.example.test"
    app.owner = OWNER
    app.stop_event = Event()
    app._first_run_attempt_port = lambda *_: None
    app._log = lambda *args, **kwargs: calls.append((args[-1], kwargs))
    app.network_isolated = isolated
    session = SimpleNamespace(owner=principal_owner, generation=1)
    admission = SimpleNamespace(app=app, session=session, principal=lambda: admission.session)
    lifecycle = OrgRegistryLifecycle(admission)
    admission.registry_lifecycle = lifecycle
    admission.org_registry_claim = lambda: object()
    lifecycle._discover = lambda registry, **kw: calls.append(("discovered", kw["pending"]))
    app.org_request_admission = admission
    app._assemble_onboarding()
    gateway.on_daemon_ready()
    assert gateway._recovery.join(10)
    return app, calls


def test_restart_resumes_interrupted_first_login_discovery_only_after_restore(tmp_path, monkeypatch):
    home = Home(tmp_path, device=_device())
    app, calls = _interrupted_app(home, monkeypatch)
    assert home.initialize_states() == [(OWNER, "completed")]
    assert calls == []
    app._organization_discovery_after_restore()
    assert calls == [("discovered", [])]


@pytest.mark.parametrize("kwargs", [
    {"login": False}, {"state": "completed"}, {"automatic": False}, {"key_suffix": "manual"},
    {"principal_owner": "someone-else"}, {"isolated": True},
])
def test_recovery_skips_unrelated_initialize_and_completed_logins(tmp_path, monkeypatch, kwargs):
    home = Home(tmp_path, device=_device())
    app, calls = _interrupted_app(home, monkeypatch, **kwargs)
    assert getattr(app, "_organization_discovery_after_restore", None) is None
    assert not calls


@pytest.mark.parametrize("change", ["shutdown", "relogin", "signed-out"])
def test_recovered_discovery_refuses_new_session_or_shutdown(tmp_path, monkeypatch, change):
    from types import SimpleNamespace

    home = Home(tmp_path, device=_device())
    app, calls = _interrupted_app(home, monkeypatch)
    if change == "shutdown":
        app.stop_event.set()
    elif change == "signed-out":
        home.identity = None
    else:
        app.org_request_admission.session = SimpleNamespace(owner=OWNER, generation=2)
    app._organization_discovery_after_restore()
    assert all(name != "discovered" for name, _ in calls)


def test_failed_device_registration_keeps_organization_discovery_stopped(tmp_path, monkeypatch):
    from mobe.core.app.application.onboarding.provisioning import DeviceProvisioningError

    home = Home(tmp_path)
    home.provisioner.error = DeviceProvisioningError("device unavailable")
    app, calls = _interrupted_app(home, monkeypatch)
    assert home.initialize_states() == [(OWNER, "unknown")]
    app._organization_discovery_after_restore()
    assert not calls


def test_registry_error_after_recovery_keeps_login_and_hides_private_details(tmp_path, monkeypatch):
    from mobe.kernel import ipc_errors

    home = Home(tmp_path, device=_device())
    app, calls = _interrupted_app(home, monkeypatch)

    def unavailable():
        raise RuntimeError("private details")

    app.org_request_admission.org_registry_claim = unavailable
    app._organization_discovery_after_restore()
    assert home.initialize_states() == [(OWNER, "completed")]
    assert calls == [("org.discovery.failed", {"code": ipc_errors.DAEMON_ERROR})]
