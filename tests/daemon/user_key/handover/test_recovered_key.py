"""A key that offline recovery made usable again reaches the sidecar without a new start or login."""

from __future__ import annotations

import json

import pytest

from mobe.core.app.application.netendpoints.reconciliation import signing_keys
from mobe.core.app.application.onboarding.lifecycle import recovery as startup
from mobe.core.app.application.onboarding.account_lifecycle import ServingOnboardingGateway
from mobe.identity import read_device_record
from mobe.kernel import atomic_json_write


def _write(daemon, **changes):
    atomic_json_write(daemon.path, {**daemon.record(), **changes})
    daemon.path.chmod(0o600)


def _hand_over(daemon, now):
    before = len(daemon.sidecar.calls)
    signing_keys.handover_for(daemon.app).run(now=now)
    return [params["publicKey"] for _, params in daemon.sidecar.calls[before:]]


def _recovery(daemon, monkeypatch, *, installed_before):
    monkeypatch.setattr(startup, "machine_identity", lambda: daemon.reading.value)
    app = daemon.app
    if installed_before:
        from mobe.core.app.onboarding.operations import OperationService

        app._onboarding_port = ServingOnboardingGateway(
            operations=OperationService.open(app.state_dir / "onboarding"), home=daemon.home, state_dir=app.state_dir)
    app._assemble_onboarding()
    assert isinstance(app._onboarding_port, ServingOnboardingGateway)
    return app._onboarding_port._recovery


@pytest.mark.parametrize("installed_before", [False, True])
def test_a_restored_key_is_handed_over_after_a_refused_attempt(daemon, monkeypatch, installed_before):
    daemon.store.ensure()
    _write(daemon, state="quarantined")
    recovery = _recovery(daemon, monkeypatch, installed_before=installed_before)
    daemon.app._sidecar_installed()
    assert _hand_over(daemon, 0.0) == []
    recovery.run()
    assert daemon.record()["state"] == "unbound"
    assert _hand_over(daemon, 10.0) == [daemon.record()["publicKey"]]
    assert _hand_over(daemon, 20.0) == []


def test_a_recovery_without_a_usable_key_asks_for_nothing(daemon, monkeypatch):
    daemon.store.ensure()
    _write(daemon, state="quarantined", machineFingerprint="another-machine")
    recovery = _recovery(daemon, monkeypatch, installed_before=False)
    asked = []
    monkeypatch.setattr(signing_keys.SigningKeyHandover, "request", lambda self: asked.append(self))
    recovery.run()
    assert json.loads(daemon.path.read_text())["state"] == "quarantined" and asked == []


def test_a_failing_request_does_not_change_the_recovery_result(daemon, monkeypatch):
    daemon.store.ensure()
    recovery = _recovery(daemon, monkeypatch, installed_before=False)

    def fail():
        raise RuntimeError("no hand-over")

    recovery.user_key_ready = fail
    device = read_device_record(daemon.home)
    assert recovery._ensure_user_key(device.owner, device, existing_only=True)["state"] == "unbound"
