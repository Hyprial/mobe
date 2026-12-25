"""A hand-over that outlives its account, device or daemon creates nothing and sends nothing; a newer one still runs."""

from __future__ import annotations

import json

import pytest

from mobe.core.app.application.netendpoints.reconciliation import signing_keys
from mobe.core.domain.cells.kinds.user.onboarding.logout import remove_logout_artifacts
from mobe.identity import DeviceRecord, UserKey, write_device_record

OTHER = "abcdefabcdef4abc8abcabcdefabcdef"


def _change(daemon, change):
    settings = json.loads((daemon.home / "settings.json").read_text())
    if change == "account-cleared":
        remove_logout_artifacts(daemon.home)
    elif change == "device-changed":
        write_device_record(daemon.home, DeviceRecord(
            "test-node", daemon.app.owner, "nodekey:server", "nodekey:client", device_uid=OTHER,
            name="synthetic-device",
        ))
    elif change == "stop-set":
        daemon.app.stop_event.set()
    signing_keys.handover_for(daemon.app).request()
    return settings


def _restore(daemon, change, settings):
    if change == "account-cleared":
        (daemon.home / "settings.json").write_text(json.dumps(settings))
    elif change == "stop-set":
        daemon.app.stop_event.clear()


def _handed_now(daemon, change):
    """What the current device may hand over: its own record, never another device's."""
    record = daemon.record()
    uid = OTHER if change == "device-changed" else daemon.store.device_uid
    if record["device_uid"] != uid or record["state"] != "unbound":
        return []
    return [("signing-key-set", {"deviceUid": uid, "publicKey": record["public_key"]})]


CHANGES = ["account-cleared", "device-changed", "stop-set", "newer-request"]


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_during_the_machine_reading_creates_and_sends_nothing(daemon, monkeypatch, change):
    known, changed = daemon.reading.value, []

    def reading():
        if not changed:
            changed.append(_change(daemon, change))
        return known

    monkeypatch.setattr(signing_keys, "machine_identity", reading)
    job = signing_keys.handover_for(daemon.app)
    job.request()
    job.run(now=0.0)
    assert daemon.path.exists() is (change == "newer-request")
    assert daemon.sidecar.calls == [] and daemon.log == []
    assert job._settled != job._requested
    _restore(daemon, change, changed[0])
    job.run(now=10.0)
    assert job._settled == job._requested
    assert daemon.sidecar.calls == _handed_now(daemon, change) != []


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_after_the_key_file_is_released_sends_nothing(daemon, monkeypatch, change):
    daemon.store.ensure()
    original, changed = UserKey.Store.ensure_absent_only, []

    def released(self, **kwargs):
        answer = original(self, **kwargs)
        if not changed:
            changed.append(_change(daemon, change))
        return answer

    monkeypatch.setattr(UserKey.Store, "ensure_absent_only", released)
    job = signing_keys.handover_for(daemon.app)
    job.request()
    job.run(now=0.0)
    assert daemon.sidecar.calls == [] and daemon.log == []
    assert job._settled != job._requested
    _restore(daemon, change, changed[0])
    job.run(now=10.0)
    assert job._settled == job._requested
    assert daemon.sidecar.calls == _handed_now(daemon, change)


@pytest.mark.parametrize("place", ["machine-reading", "after-the-key-file"])
def test_a_stale_pass_without_a_newer_request_ends_quietly(daemon, monkeypatch, place):
    if place == "machine-reading":
        known = daemon.reading.value

        def reading():
            remove_logout_artifacts(daemon.home)
            return known

        monkeypatch.setattr(signing_keys, "machine_identity", reading)
    else:
        daemon.store.ensure()
        original = UserKey.Store.ensure_absent_only

        def released(self, **kwargs):
            answer = original(self, **kwargs)
            remove_logout_artifacts(daemon.home)
            return answer

        monkeypatch.setattr(UserKey.Store, "ensure_absent_only", released)
    job = signing_keys.handover_for(daemon.app)
    job.request()
    job.run(now=0.0)
    assert job._settled == job._requested
    assert daemon.path.exists() is (place != "machine-reading")
    assert daemon.sidecar.calls == [] and daemon.log == []
