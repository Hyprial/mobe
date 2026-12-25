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
    principal_owner=OWNER, isolated=False, offline=False,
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
    app._owed_startup_replay = object() if offline else None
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


class _Retry:
    """An interrupted first login whose registry and sidecar can be switched on."""

    def __init__(self, home, monkeypatch, *, offline=True) -> None:
        from types import SimpleNamespace

        from mobe.core.app.composition.tailnet import startup
        from mobe.identity import OrgRegistryUnavailable

        self.app, self.calls = _interrupted_app(home, monkeypatch, offline=offline)
        self.online = self.sidecar = False
        self.asked = 0
        self.now = 1000.0
        clock = SimpleNamespace(monotonic=lambda: self.now)
        monkeypatch.setattr(startup, "time", clock)

        def claim():
            self.asked += 1
            if not self.online:
                raise OrgRegistryUnavailable("network-unreachable")
            return object()

        self.app.org_request_admission.org_registry_claim = claim
        self.app._forwarding_supervisor = SimpleNamespace(endpoints=lambda: object() if self.sidecar else None)

    def tick(self) -> None:
        from mobe.core.app.composition.tailnet import retry_owed_discovery

        retry_owed_discovery(self.app)
        worker = getattr(self.app, "_restore_thread", None)
        if worker is not None:
            worker.join(10.0)
            assert not worker.is_alive()

    def count(self, event: str) -> int:
        return [name for name, _ in self.calls].count(event)


def test_a_search_that_failed_offline_is_retried_until_it_succeeds_once(tmp_path, monkeypatch):
    home = Home(tmp_path, device=_device())
    retry = _Retry(home, monkeypatch)
    retry.app._organization_discovery_after_restore()
    retry.tick()
    assert (retry.asked, retry.count("discovered")) == (1, 0)

    retry.sidecar = True
    retry.tick()
    retry.tick()
    assert retry.asked == 2
    assert retry.count("org.discovery.failed") == 1

    retry.online = True
    retry.now += 31.0
    retry.tick()
    assert (retry.asked, retry.count("discovered"), retry.count("org.discovery.recovered")) == (3, 1, 1)
    retry.now += 31.0
    retry.tick()
    assert retry.asked == 3
    assert home.gateway()._recovery.interrupted_first_login() is None


def test_a_search_that_failed_on_a_start_with_a_network_is_not_retried(tmp_path, monkeypatch):
    retry = _Retry(Home(tmp_path, device=_device()), monkeypatch, offline=False)
    retry.sidecar = True
    retry.app._organization_discovery_after_restore()
    retry.online = True
    retry.tick()
    assert (retry.asked, retry.count("discovered")) == (1, 0)


def test_an_organization_found_by_the_first_search_is_not_searched_again(tmp_path, monkeypatch):
    retry = _Retry(Home(tmp_path, device=_device()), monkeypatch)
    retry.sidecar = retry.online = True
    retry.app._organization_discovery_after_restore()
    retry.tick()
    assert (retry.asked, retry.count("discovered")) == (1, 1)


def test_another_sign_in_ends_the_retry(tmp_path, monkeypatch):
    from types import SimpleNamespace

    retry = _Retry(Home(tmp_path, device=_device()), monkeypatch)
    retry.app._organization_discovery_after_restore()
    retry.sidecar = retry.online = True
    first = retry.app.org_request_admission.session
    retry.app.org_request_admission.session = SimpleNamespace(owner=OWNER, generation=2)
    retry.tick()
    retry.app.org_request_admission.session = first
    retry.now += 31.0
    retry.tick()
    assert (retry.asked, retry.count("discovered")) == (1, 0)


def test_a_search_that_is_still_running_is_not_started_again(tmp_path, monkeypatch):
    from threading import Event

    from mobe.core.app.composition.tailnet import retry_owed_discovery

    retry = _Retry(Home(tmp_path, device=_device()), monkeypatch)
    retry.app._organization_discovery_after_restore()
    retry.sidecar = True
    entered, finish = Event(), Event()
    searches = []

    def claim():
        searches.append(True)
        entered.set()
        assert finish.wait(10.0)
        return object()

    retry.app.org_request_admission.org_registry_claim = claim
    try:
        retry_owed_discovery(retry.app)
        assert entered.wait(10.0)
        retry.now += 31.0
        retry_owed_discovery(retry.app)
        assert retry.app._restore_thread.is_alive()
    finally:
        finish.set()
    retry.tick()
    assert (len(searches), retry.count("discovered")) == (1, 1)


@pytest.mark.parametrize("settled", ["found", "failed"])
def test_a_search_that_ends_during_the_check_is_not_started_again(tmp_path, monkeypatch, settled):
    from types import SimpleNamespace

    retry = _Retry(Home(tmp_path, device=_device()), monkeypatch)
    retry.app._organization_discovery_after_restore()
    retry.sidecar = True
    owed = retry.app._owed_discovery

    def ends() -> bool:
        if settled == "found":
            retry.app._owed_discovery = None
        else:
            owed.due_at = retry.now + 30.0
        return False

    owed.worker = SimpleNamespace(is_alive=ends)
    retry.tick()
    assert retry.asked == 1
