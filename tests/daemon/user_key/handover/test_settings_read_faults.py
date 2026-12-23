"""A fault while settings.json is read is a file error: the hand-over tries again, a limited number of times."""

from __future__ import annotations

import errno
import os

import pytest

from mobe.core.app.application.netendpoints.reconciliation import signing_keys


@pytest.fixture
def faults(daemon, monkeypatch):
    """Fail the next opens of this home's settings file; every other open is real."""
    path, real_open, state = str(daemon.home / "settings.json"), os.open, {"left": 0, "seen": 0, "errno": errno.EIO}

    def opening(target, *args, **kwargs):
        if str(target) == path and state["left"]:
            state["left"] -= 1
            state["seen"] += 1
            raise OSError(state["errno"], "synthetic read fault")
        return real_open(target, *args, **kwargs)

    monkeypatch.setattr(os, "open", opening)
    return state


def _seconds(daemon, start, stop):
    for now in range(start, stop):
        signing_keys.handover_for(daemon.app).run(now=float(now))


def test_one_read_fault_is_retried_in_the_next_cycle(daemon, faults):
    faults["left"] = 1
    daemon.app._sidecar_installed()
    _seconds(daemon, 0, 10)
    assert faults["seen"] == 1 and daemon.sidecar.calls == []
    _seconds(daemon, 10, 11)
    assert len(daemon.sidecar.calls) == 1
    _seconds(daemon, 11, 101)
    assert len(daemon.sidecar.calls) == 1


def test_a_lasting_read_fault_stops_after_seven_attempts_until_the_next_start(daemon, faults):
    faults["left"] = 10 ** 6
    daemon.app._sidecar_installed()
    _seconds(daemon, 0, 60)
    assert faults["seen"] == 6
    _seconds(daemon, 60, 500)
    assert faults["seen"] == 7 and daemon.sidecar.calls == []
    faults["left"] = 0
    _seconds(daemon, 500, 520)
    assert daemon.sidecar.calls == []
    daemon.app._sidecar_installed()
    _seconds(daemon, 520, 521)
    assert len(daemon.sidecar.calls) == 1


@pytest.mark.parametrize("content", ["{", "[]", None])
def test_settings_that_are_wrong_and_not_unreadable_end_at_once(daemon, monkeypatch, content):
    attempts, hand_over = [], signing_keys.hand_over
    monkeypatch.setattr(signing_keys, "hand_over", lambda app, **kw: attempts.append(app) or hand_over(app, **kw))
    settings = daemon.home / "settings.json"
    settings.unlink()
    if content is None:
        settings.mkdir()
    else:
        settings.write_text(content)
    daemon.app._sidecar_installed()
    _seconds(daemon, 0, 100)
    assert len(attempts) == 1 and daemon.sidecar.calls == []


@pytest.mark.parametrize("lasting", [False, True])
def test_a_symlink_answer_ends_at_once_and_waits_for_a_new_mark(daemon, faults, lasting):
    faults.update(errno=errno.ELOOP, left=10 ** 6 if lasting else 1)
    daemon.app._sidecar_installed()
    _seconds(daemon, 0, 1)
    assert faults["seen"] == 1
    faults["left"] = 0
    _seconds(daemon, 1, 100)
    assert faults["seen"] == 1 and daemon.sidecar.calls == []


def test_an_unreadable_machine_identity_is_a_file_error(daemon):
    from mobe.kernel import MachineIdentity

    known, daemon.reading.value = daemon.reading.value, MachineIdentity("unreadable", "test", None)
    daemon.app._sidecar_installed()
    _seconds(daemon, 0, 60)
    assert daemon.sidecar.calls == [] and not (daemon.store.root / "key.json").exists()
    daemon.reading.value = known
    _seconds(daemon, 60, 61)
    assert daemon.sidecar.calls == [("signing-key-set", {"deviceUid": daemon.store.device_uid,
                                                         "publicKey": daemon.record()["publicKey"]})]
